"""Immutable account-ledger writes and derived projection updates."""
from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.utils import timezone

from marketdata.currency import holding_value_to_toman, is_tse_priced, to_toman

from portfolio.models import (
    Account,
    Asset,
    HOUSE_AREA_SQM,
    Holding,
    LedgerEntry,
    Liability,
    Price,
    Snapshot,
    USD_QUOTED_KEYS,
    positive_price_q,
)
from .timeline import house_area_as_of, house_marks_as_of
from .price_history import correction_history
from .returns import bump_price_epoch
from .valuation import _house_value, asset_value, invalidate_prices_cache
from collections import defaultdict, deque
from django.db.models import Q
from marketdata.integrity import MAX_FORWARD_FILL_SESSIONS
from marketdata.models import GoldCurrencyHistory, MarketCandle
from marketdata.provenance import (
    BRS_SERIES_ENDPOINTS,
    STOCK_SERIES_ENDPOINTS,
    daily_bar_price,
    rejected_pairs,
    toman_rate_kwargs,
    toman_rate_tables,
)


class LedgerError(Exception):
    pass


def _decimal(value, field: str, *, required: bool = False, allow_zero: bool = False) -> Decimal | None:
    if value in (None, ""):
        if required:
            raise LedgerError(f"{field} is required.")
        return None
    try:
        result = Decimal(str(value))
    except (TypeError, ValueError, ArithmeticError):
        raise LedgerError(f"{field} must be a number.") from None
    if allow_zero:
        if result < 0:
            raise LedgerError(f"{field} must be positive or zero.")
    else:
        if result <= 0:
            raise LedgerError(f"{field} must be positive.")
    return result


# `_holding_delta` and `_apply_projection` used to live here: an incremental
# apply-one-entry path that duplicated the house-mark-replaces rule, the negative
# balance guards and the mortgage/Liability sync now owned by
# `_projection_state` / `rebuild_projections`. Nothing had called them since
# every write started replaying the whole ledger, and a second copy of those
# rules is exactly the kind of thing that drifts out of agreement in silence.


# Kinds that ARE a cash movement: recording one is what opts a portfolio into
# cash tracking, so they always move the balance.
CASH_KINDS = frozenset({
    LedgerEntry.Kind.OPENING_CASH,
    LedgerEntry.Kind.DEPOSIT,
    LedgerEntry.Kind.WITHDRAWAL,
    LedgerEntry.Kind.DIVIDEND,
    LedgerEntry.Kind.FEE,
})

# The two kinds that state what a property is worth. A property is a SERIES of
# these -- the opening plus one row per revaluation -- not a single position, and
# four places were independently re-testing the same pair.
HOUSE_MARK_KINDS = frozenset({
    LedgerEntry.Kind.OPENING_POSITION,
    LedgerEntry.Kind.VALUATION_MARK,
})

# Which rows may declare `cost_basis_tomans` -- what was PAID, as opposed to
# what the row is worth. Only the kinds that record something already owned:
# a buy states its price in `price_tomans` and needs no second answer.
#
# `VALUATION_MARK` is in the set because of the account-level rule in
# `record_house_mark`: a property acquired after the account's baseline is a
# mark, not an opening, and it was still bought at a price. Marks REPLACE, so
# `performance._position_metrics` reads the LATEST declaration, which is also
# what makes a mistyped basis correctable.
COST_BASIS_KINDS = frozenset({
    LedgerEntry.Kind.OPENING_POSITION,
    LedgerEntry.Kind.VALUATION_MARK,
})


def _cash_delta(
    kind: str, amount: Decimal, reverse: bool, track_cash: bool = True
) -> Decimal:
    """Signed change to the cash balance.

    A trade settles against the balance only when the portfolio actually tracks
    cash. Otherwise the money is assumed to have come from, and to go back to,
    somewhere outside the tracked portfolio, and a buy is simply a position.
    Booking every buy as a funded purchase meant a portfolio that had never
    recorded a deposit was refused the first time it recorded a trade -- the
    error surfaced as "Insufficient cash balance" after the user pressed save,
    which is why trades appeared to hover unsaved.
    """
    direction = Decimal("-1") if reverse else Decimal("1")
    is_trade = kind in {LedgerEntry.Kind.BUY, LedgerEntry.Kind.SELL}
    if is_trade and not track_cash:
        return Decimal("0")
    if kind in {
        LedgerEntry.Kind.OPENING_CASH,
        LedgerEntry.Kind.DEPOSIT,
        LedgerEntry.Kind.SELL,
        LedgerEntry.Kind.DIVIDEND,
    }:
        return amount * direction
    if kind in {
        LedgerEntry.Kind.WITHDRAWAL,
        LedgerEntry.Kind.BUY,
        LedgerEntry.Kind.FEE,
    }:
        return -amount * direction
    return Decimal("0")


def _whole_toman(value):
    return value.quantize(Decimal("1"), rounding=ROUND_HALF_UP) if value is not None else None


@transaction.atomic
def create_ledger_entry(
    *, account: Account, kind: str, occurred_at=None, asset: Asset | None = None,
    quantity=None, unit_price_tomans=None, amount_tomans=None,
    area_sqm=None, mortgage_deduction_tomans=None, cost_basis_tomans=None,
    source: str = "manual", note: str = "", external_id: str = "",
    import_batch=None,
) -> LedgerEntry:
    if kind not in LedgerEntry.Kind.values:
        raise LedgerError("Invalid ledger entry kind.")
    if source not in {"manual", "csv", "system"}:
        raise LedgerError("Invalid ledger entry source.")
    occurred_at = occurred_at or timezone.now()
    if occurred_at > timezone.now():
        raise LedgerError("occurred_at cannot be in the future.")

    quantity = _decimal(quantity, "quantity", required=kind in {
        LedgerEntry.Kind.OPENING_POSITION, LedgerEntry.Kind.BUY, LedgerEntry.Kind.SELL,
        LedgerEntry.Kind.RIGHTS_ISSUE,
    })
    unit_price = _decimal(unit_price_tomans, "unit_price_tomans")
    amount = _decimal(
        amount_tomans,
        "amount_tomans",
        required=kind in {
            LedgerEntry.Kind.OPENING_CASH,
            LedgerEntry.Kind.DEPOSIT,
            LedgerEntry.Kind.WITHDRAWAL,
            LedgerEntry.Kind.DIVIDEND,
            LedgerEntry.Kind.FEE,
        },
    )
    amount = _whole_toman(amount)
    if amount is not None and amount <= 0 and kind in CASH_KINDS:
        raise LedgerError("amount_tomans must be at least 1 Toman.")
    area = _decimal(area_sqm, "area_sqm")
    mortgage = _decimal(
        mortgage_deduction_tomans, "mortgage_deduction_tomans", allow_zero=True
    )
    mortgage = _whole_toman(mortgage)
    cost_basis = _decimal(cost_basis_tomans, "cost_basis_tomans")
    if cost_basis is not None and kind not in COST_BASIS_KINDS:
        # A buy already states what was paid, in `price_tomans`. Accepting a
        # second answer on the same row would leave two prices for one purchase
        # and no rule for which one the P&L should believe.
        raise LedgerError(
            "A purchase price can only be declared on a position you already own."
        )
    if kind in {
        LedgerEntry.Kind.OPENING_POSITION,
        LedgerEntry.Kind.BUY,
        LedgerEntry.Kind.SELL,
        LedgerEntry.Kind.DIVIDEND,
        LedgerEntry.Kind.RIGHTS_ISSUE,
    } and asset is None:
        raise LedgerError("asset_key is required for this entry kind.")
    if kind in {LedgerEntry.Kind.BUY, LedgerEntry.Kind.SELL}:
        if unit_price is None:
            try:
                unit_price = resolve_historical_price(asset, occurred_at)
            except PriceResolutionError as exc:
                raise LedgerError(str(exc)) from exc
        if asset.key not in USD_QUOTED_KEYS:
            unit_price = _whole_toman(unit_price)
        # A quantity x price product, so it crosses the TSE Rial/Toman boundary
        # exactly like a valuation does. It reads as Toman everywhere
        # downstream -- `_projection_state` debits `Account.cash_balance_tomans`
        # with it, `timeline.cash_as_of` feeds TWR boundaries from it. Under the
        # old 1/10-share convention `qty x rial` happened to land on Toman with
        # no conversion, which is why this was correct and why it did not look
        # like a product.
        amount = holding_value_to_toman(
            asset, quantity * unit_price
        ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    elif unit_price is not None and (asset is None or asset.key not in USD_QUOTED_KEYS):
        unit_price = _whole_toman(unit_price)
    if area is not None or mortgage is not None:
        # A revaluation carries the same terms as the opening it supersedes, so
        # both house mark kinds may set them. Anything else still may not.
        if kind not in HOUSE_MARK_KINDS or not asset or not asset.is_house:
            raise LedgerError(
                "Real-estate baseline fields require a house opening position."
            )
    if asset and asset.is_house and kind == LedgerEntry.Kind.OPENING_POSITION:
        area = area or HOUSE_AREA_SQM
        # No mortgage supplied means no mortgage. Defaulting to a hard-coded
        # figure here used to invent debt the user never entered (and, since
        # 0017, a phantom Liability row on top of it).
        mortgage = mortgage or Decimal("0")

    account = Account.objects.select_for_update().get(pk=account.pk)
    # Checked here so a clash is a 400, not an IntegrityError 500. Only live
    # rows hold an id; a removed one gave it up (migration 0048).
    if external_id and LedgerEntry.objects.filter(
        account=account, external_id=external_id[:120]
    ).exists():
        raise LedgerError("external_id already exists.")
    if kind in {LedgerEntry.Kind.OPENING_CASH, LedgerEntry.Kind.OPENING_POSITION}:
        if account.tracking_started_at and account.tracking_started_at != occurred_at:
            raise LedgerError("Opening entries must share the tracking start timestamp.")
        account.tracking_started_at = occurred_at
        account.ledger_complete = True
        account.save(update_fields=["tracking_started_at", "ledger_complete", "updated_at"])

    entry = LedgerEntry.objects.create(
        account=account,
        asset=asset,
        kind=kind,
        quantity=quantity,
        price_tomans=unit_price,
        amount_tomans=amount,
        area_sqm=area,
        mortgage_deduction_tomans=mortgage,
        cost_basis_tomans=cost_basis,
        timestamp=occurred_at,
        source=source,
        note=note[:200],
        external_id=external_id[:120],
        import_batch=import_batch,
    )
    # A manual asset has no feed, so a price only exists if someone states one.
    # Stating one on the ledger entry left it there and nowhere else: the asset
    # still had no Price row, so it valued as "unavailable" and contributed 0 to
    # the total -- recording a Swiss bar you already own made it vanish from your
    # net worth. Only filled when the asset has no price at all, so a backdated
    # entry can never overwrite a more recent mark with a stale figure.
    if (
        asset is not None
        and asset.is_manual
        and not asset.is_house
        and unit_price is not None
    ):
        from portfolio.models import Price

        if not Price.objects.filter(asset=asset).exists():
            record_manual_price(asset, unit_price)
    _commit_projections(account)
    return entry


def record_existing_position(
    *, account: Account, asset: Asset, quantity, occurred_at=None,
    unit_price_tomans=None, cost_basis_tomans=None, note: str = "",
    source: str = "manual", external_id: str = "", import_batch=None,
) -> LedgerEntry:
    """Record something the user says they already own.

    Always an opening, stamped at the account's baseline. Openings must share
    `tracking_started_at` -- the baseline is one moment -- and answering the
    request with a 400 saying so was useless to the user, since nothing they
    could type would satisfy it.

    Booking it as a BUY instead was tried and is worse. A buy is a funded
    purchase: once an account has recorded any cash movement, `_projection_state`
    settles trades against the balance, so declaring a position you already held
    would debit money that never moved -- draining the balance, or failing the
    replay outright with "negative cash". Nothing entered the portfolio; only
    the record of it did.

    So the date is clamped rather than the kind changed. What is lost is the
    acquisition DATE. What is not lost is the acquisition PRICE:
    `cost_basis_tomans` records what was paid per unit, and
    `performance._position_metrics` reads it as a known basis. Without it an
    opening is basis-unknown by construction, so a portfolio built by declaring
    what you already own could never show a gain -- only a current value.

    The two price arguments are different questions and both are passed
    through. `unit_price_tomans` is what the thing is worth NOW, which
    `create_ledger_entry` uses to seed the first `Price` row of a MANUAL asset
    that has no feed. `cost_basis_tomans` is what it cost THEN. Answering the
    second with the first would restate today's gold price as whatever was paid
    for the gram in 1402.
    House marks do not come through here; `record_house_mark` owns that pair.
    """
    occurred_at = occurred_at or timezone.now()
    return create_ledger_entry(
        account=account, asset=asset, kind=LedgerEntry.Kind.OPENING_POSITION,
        quantity=quantity, unit_price_tomans=unit_price_tomans,
        cost_basis_tomans=cost_basis_tomans,
        occurred_at=account.tracking_started_at or occurred_at,
        source=source, note=note, external_id=external_id,
        import_batch=import_batch,
    )


@transaction.atomic
def reverse_ledger_entry(*, user, account_id: int, entry_id: int) -> LedgerEntry:
    entry = (
        # `of=("self",)`: the user join would otherwise lock the account row
        # too, ahead of the pk-ordered account lock, and two opposite moves
        # would deadlock.
        LedgerEntry.objects.select_for_update(of=("self",))
        .get(pk=entry_id, account_id=account_id, account__user=user)
    )
    if entry.removed_at is not None:
        raise LedgerError("Restore this entry before reversing it.")
    if LedgerEntry.objects.filter(reversal_of=entry).exists():
        raise LedgerError("Ledger entry has already been reversed.")
    account = Account.objects.select_for_update().get(pk=entry.account_id)
    reversal = LedgerEntry.objects.create(
        account=account,
        asset=entry.asset,
        kind=entry.kind,
        quantity=entry.quantity,
        price_tomans=entry.price_tomans,
        amount_tomans=entry.amount_tomans,
        area_sqm=entry.area_sqm,
        mortgage_deduction_tomans=entry.mortgage_deduction_tomans,
        cost_basis_tomans=entry.cost_basis_tomans,
        timestamp=timezone.now(),
        source="system",
        note=f"Reversal of ledger entry {entry.pk}",
        reversal_of=entry,
    )
    _commit_projections(account)
    return reversal


@transaction.atomic
def update_ledger_entry(
    *, user, account_id: int, entry_id: int, quantity=None,
    unit_price_tomans=None, amount_tomans=None, area_sqm=None,
    cost_basis_tomans=None, occurred_at=None,
    note=None, kind=None, target_account_id=None, asset=None,
) -> LedgerEntry:
    """Mutate a ledger row in place, then rebuild holdings/cash from the timeline."""
    entry = (
        # `of=("self",)`: the user join would otherwise lock the account row
        # too, ahead of the pk-ordered account lock, and two opposite moves
        # would deadlock.
        LedgerEntry.objects.select_for_update(of=("self",))
        .get(pk=entry_id, account_id=account_id, account__user=user)
    )
    if entry.removed_at is not None:
        raise LedgerError("Restore this entry before editing it.")
    previous = {
        field.attname: (value.isoformat() if hasattr(value, "isoformat") else str(value) if isinstance(value, Decimal) else value)
        for field in entry._meta.concrete_fields
        if field.name != "revisions"
        for value in [getattr(entry, field.attname)]
    }
    was = (entry.asset, entry.quantity)
    old_account = entry.account
    destination = old_account
    if target_account_id is not None:
        destination = Account.objects.filter(pk=target_account_id, user=user).first()
        if destination is None:
            raise LedgerError("Portfolio not found.")
    locked = {
        a.pk: a for a in
        Account.objects.select_for_update().filter(pk__in=[old_account.pk, destination.pk]).order_by("pk")
    }
    old_account, destination = locked[old_account.pk], locked[destination.pk]
    moving = destination.pk != old_account.pk
    # A property is a series of marks that REPLACE each other per account, so
    # moving one mark alone leaves a holding (and its derived mortgage) in both
    # portfolios. Its whole live series moves together.
    series = []
    if moving and entry.asset_id and entry.asset.is_house:
        if (
            LedgerEntry.objects.filter(account=destination, asset_id=entry.asset_id).exists()
            or Holding.objects.filter(account=destination, asset_id=entry.asset_id).exists()
        ):
            raise LedgerError("That portfolio already holds this property.")
        series = list(
            LedgerEntry.objects.select_for_update()
            .filter(account=old_account, asset_id=entry.asset_id)
            .exclude(pk=entry.pk)
        )
    if moving:
        taken = [e.external_id for e in [entry, *series] if e.external_id]
        if taken and LedgerEntry.objects.filter(
            account=destination, external_id__in=taken
        ).exists():
            raise LedgerError("That portfolio already has an entry with this external_id.")
    if entry.reversal_of_id:
        raise LedgerError("Cannot edit a reversal.")
    if LedgerEntry.objects.filter(reversal_of=entry).exists():
        raise LedgerError("Cannot edit an entry that has already been reversed.")
    if asset is not None and asset.pk != entry.asset_id:
        if (kind or entry.kind) in {LedgerEntry.Kind.BUY, LedgerEntry.Kind.SELL} and unit_price_tomans is None:
            # The saved price belongs to the other asset; keeping it would book
            # a quarter coin at the price of a one-gram one.
            raise LedgerError("Enter the price for one of the new asset.")
        _correct_asset(entry, asset, destination)
    if kind is not None and kind != entry.kind:
        # Keep corrections within the same shape; changing cash into a position
        # would require an asset and is a new event rather than a correction.
        allowed = HOUSE_MARK_KINDS if entry.asset and entry.asset.is_house else (
            {LedgerEntry.Kind.BUY, LedgerEntry.Kind.SELL, LedgerEntry.Kind.OPENING_POSITION, LedgerEntry.Kind.RIGHTS_ISSUE}
            if entry.asset_id and entry.kind not in CASH_KINDS else CASH_KINDS
        )
        # A dividend is the one cash kind tied to an asset (the
        # `ledger_dividend_asset` constraint): it cannot gain or lose one here.
        if (kind == LedgerEntry.Kind.DIVIDEND) != (entry.kind == LedgerEntry.Kind.DIVIDEND):
            allowed = set()
        if kind not in allowed:
            raise LedgerError("This type is not valid for this entry.")
        if kind == LedgerEntry.Kind.RIGHTS_ISSUE and entry.asset.asset_class != Asset.AssetClass.STOCK:
            raise LedgerError("Extra shares require a stock.")
        # An opening's `price_tomans` is what it is worth NOW and its
        # `cost_basis_tomans` what was paid; a trade's `price_tomans` is what
        # was paid. Carry the paid price across, or a re-kind silently re-prices
        # the position and moves cash nobody moved.
        trade_kinds = {LedgerEntry.Kind.BUY, LedgerEntry.Kind.SELL}
        if kind in trade_kinds and entry.kind not in trade_kinds and unit_price_tomans is None:
            if entry.cost_basis_tomans is None:
                raise LedgerError("Enter the price paid to record this as a trade.")
            entry.price_tomans = entry.cost_basis_tomans
        if (
            kind in COST_BASIS_KINDS and entry.kind in trade_kinds
            and cost_basis_tomans is None and entry.cost_basis_tomans is None
        ):
            entry.cost_basis_tomans = entry.price_tomans
        entry.kind = kind
        if kind not in COST_BASIS_KINDS:
            entry.cost_basis_tomans = None
        if kind not in {LedgerEntry.Kind.BUY, LedgerEntry.Kind.SELL} and kind not in CASH_KINDS:
            entry.amount_tomans = None
    entry.account = destination
    if occurred_at is not None:
        if occurred_at > timezone.now():
            raise LedgerError("occurred_at cannot be in the future.")
        entry.timestamp = occurred_at
    if note is not None:
        entry.note = note[:200]
    if quantity is not None:
        entry.quantity = _decimal(quantity, "quantity", required=True)
    # Only a changed count is judged, so an old fraction cannot block a note.
    if (
        was != (entry.asset, entry.quantity)
        and entry.asset and entry.asset.quantity_step == "1"
        and entry.quantity is not None and entry.quantity % 1
    ):
        raise LedgerError("This one is counted in whole units — enter a whole number.")
    if unit_price_tomans is not None:
        entry.price_tomans = _decimal(unit_price_tomans, "unit_price_tomans", required=True)
    if amount_tomans is not None:
        entry.amount_tomans = _whole_toman(_decimal(amount_tomans, "amount_tomans", required=True))
        if entry.amount_tomans <= 0:
            raise LedgerError("amount_tomans must be at least 1 Toman.")
    if area_sqm is not None:
        # Same rule create_ledger_entry applies: only a house mark carries a size.
        if not (entry.asset and entry.asset.is_house) or entry.kind not in HOUSE_MARK_KINDS:
            raise LedgerError("Only a property entry has a size in square meters.")
        entry.area_sqm = _decimal(area_sqm, "area_sqm", required=True)
    if cost_basis_tomans is not None:
        # Correcting what you paid must be possible, or the first typo is
        # permanent -- the same failure `area_sqm` had, where the endpoint took
        # the field, dropped it, and answered 200.
        if entry.kind not in COST_BASIS_KINDS:
            raise LedgerError(
                "A purchase price can only be declared on a position you already own."
            )
        entry.cost_basis_tomans = _decimal(
            cost_basis_tomans, "cost_basis_tomans", required=True
        )
    if entry.kind in {LedgerEntry.Kind.BUY, LedgerEntry.Kind.SELL}:
        qty = entry.quantity
        price = entry.price_tomans
        if qty is None or price is None:
            raise LedgerError("Buy/sell entries need quantity and unit price.")
        entry.amount_tomans = holding_value_to_toman(
            entry.asset, qty * price
        ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    opening_kinds = [LedgerEntry.Kind.OPENING_POSITION, LedgerEntry.Kind.OPENING_CASH]
    # Reversal pairs net to nothing (see `active_entries`), so neither half of
    # one is an opening that has to sit at the baseline.
    reversed_pks = set(
        LedgerEntry.objects.filter(reversal_of__in=series).values_list("reversal_of_id", flat=True)
    )
    arriving = [
        e for e in [entry, *series]
        if e.kind in opening_kinds and e.reversal_of_id is None and e.pk not in reversed_pks
    ]
    if arriving:
        moved_pks = {e.pk for e in [entry, *series]}
        resident = [e for e in active_entries(destination, kinds=opening_kinds) if e.pk not in moved_pks]
        stamps = {e.timestamp for e in [*arriving, *resident]}
        if len(stamps) > 1:
            raise LedgerError("Opening entries must share the tracking start timestamp.")
        # The same rule create_ledger_entry applies: an opening sits AT the
        # baseline, it does not move it -- TWR is measured from there. The one
        # exception is correcting the date of the portfolio's only opening,
        # which is what the baseline was taken from.
        correcting_sole_opening = (
            not moving and not resident and previous["kind"] in opening_kinds
        )
        baseline = destination.tracking_started_at
        stamp = next(iter(stamps))
        if baseline is not None and stamp != baseline and not correcting_sole_opening:
            raise LedgerError("An opening must be dated at this portfolio's tracking start.")
        destination.tracking_started_at = stamp
        destination.save(update_fields=["tracking_started_at", "updated_at"])
    opening = LedgerEntry.Kind.OPENING_POSITION
    if (
        previous["kind"] == entry.kind == opening and not moving
        and not entry.asset.is_house and was != (entry.asset, entry.quantity)
    ):
        previous["history"] = correction_history(
            entry, states=[*entry.revisions, previous],
            was=was, now=(entry.asset, entry.quantity),
        )
    entry.revisions = [*entry.revisions, previous]
    entry.save()
    for row in series:
        row.revisions = [*row.revisions, {"account_id": old_account.pk, "moved_with": entry.pk}]
        row.account = destination
        row.save(update_fields=["account", "revisions", "updated_at"])
    if moving and entry.asset_id and entry.asset.is_house:
        # Derived mortgages are rebuilt by the replay; one the user typed is
        # not, and a secured debt goes where the asset it is secured on goes.
        Liability.objects.filter(
            account=old_account, asset_id=entry.asset_id, derived=False
        ).update(account=destination)
    # The replay only manages assets the ledger still names, so a holding whose
    # last entry just left this portfolio, or became another asset, goes here.
    if was[0] and not LedgerEntry.objects.filter(account=old_account, asset=was[0]).exists():
        Holding.objects.filter(account=old_account, asset=was[0]).delete()
    _commit_projections(old_account)
    if moving:
        _commit_projections(destination)
    return entry


def _correct_asset(entry: LedgerEntry, asset: Asset, account: Account) -> None:
    """Point a wrongly recorded entry at the asset it was really about."""
    if entry.asset is None or entry.asset.is_house or asset.is_house:
        raise LedgerError("The asset of this entry cannot be changed.")
    if asset.quote_unit != entry.asset.quote_unit:
        # Its prices were typed in the old asset's unit, so they would be read
        # ten times too high or too low.
        raise LedgerError("Choose an asset that is priced in the same unit.")
    if entry.kind == LedgerEntry.Kind.RIGHTS_ISSUE and asset.asset_class != Asset.AssetClass.STOCK:
        raise LedgerError("Extra shares require a stock.")
    if asset.is_manual and not Price.objects.filter(asset=asset).exists():
        raise LedgerError("That asset has no price yet. Set its price first.")
    if (
        Holding.objects.filter(account=account, asset=asset).exists()
        and not LedgerEntry.objects.filter(account=account, asset=asset).exists()
    ):
        # The replay would replace that quantity instead of adding to it.
        raise LedgerError("That asset is already here without a ledger entry. Edit its quantity instead.")
    # Both are stored in a form that depends on the asset, so set them again.
    quantity, price = entry.quantity, entry.price_tomans
    entry.asset = asset
    entry.quantity = quantity
    # An opening's unit price is what the wrong asset was worth.
    entry.price_tomans = None if entry.kind == LedgerEntry.Kind.OPENING_POSITION else price


@transaction.atomic
def delete_ledger_entry(*, user, account_id: int, entry_id: int) -> None:
    """Retain the event, excluding it from corrected projections."""
    entry = LedgerEntry.all_objects.select_for_update(of=("self",)).get(
        pk=entry_id, account_id=account_id, account__user=user
    )
    if entry.reversal_of_id or hasattr(entry, "reversed_by"):
        raise LedgerError("Cannot remove a reversal pair.")
    if entry.removed_at is not None:
        return
    Account.objects.select_for_update().get(pk=entry.account_id)
    holding = Holding.objects.filter(account=entry.account, asset_id=entry.asset_id).first()
    metadata = {field: getattr(holding, field) for field in ["display_name", "is_hidden"]} if holding else {}
    entry.removed_at = timezone.now()
    # The state being removed, dated: `price_history._presence` reads it.
    revision = {
        "account_id": entry.account_id,
        "updated_at": entry.updated_at.isoformat(),
        "removed_at": entry.removed_at.isoformat(),
    }
    entry.revisions = [*entry.revisions, revision]
    entry.save(update_fields=["removed_at", "revisions", "updated_at"])
    _commit_projections(entry.account)
    # Replay only clears holdings of assets the visible ledger still governs, so
    # the last visible row's holding goes here. Undo rebuilds it from the row.
    if entry.asset_id and not LedgerEntry.objects.filter(
        account=entry.account, asset_id=entry.asset_id
    ).exists():
        Holding.objects.filter(account=entry.account, asset_id=entry.asset_id).delete()
        # Kept only when the holding went with the row: a holding that survives
        # keeps its own name, and restoring a snapshot would undo a later rename.
        if metadata:
            revision["holding_metadata"] = metadata
            entry.save(update_fields=["revisions"])


@transaction.atomic
def restore_ledger_entry(*, user, account_id: int, entry_id: int) -> LedgerEntry:
    entry = LedgerEntry.all_objects.select_for_update(of=("self",)).get(
        pk=entry_id, account_id=account_id, account__user=user
    )
    Account.objects.select_for_update().get(pk=entry.account_id)
    if entry.removed_at is not None:
        if entry.external_id and LedgerEntry.objects.filter(
            account_id=entry.account_id, external_id=entry.external_id
        ).exists():
            raise LedgerError("Another entry now uses this external_id; remove it before restoring this one.")
        if entry.asset_id and entry.asset.is_house and (
            LedgerEntry.objects.filter(asset_id=entry.asset_id, account__user=user)
            .exclude(account_id=entry.account_id).exists()
            or Holding.objects.filter(asset_id=entry.asset_id, account__user=user)
            .exclude(account_id=entry.account_id).exists()
        ):
            # The property moved on after this mark was removed; bringing the
            # mark back here would hold the same house in two portfolios.
            raise LedgerError("This property is now in another portfolio.")
        baseline = entry.account.tracking_started_at
        if (
            entry.kind in {LedgerEntry.Kind.OPENING_POSITION, LedgerEntry.Kind.OPENING_CASH}
            and baseline is not None and entry.timestamp != baseline
        ):
            raise LedgerError("The tracking start has changed since this opening was removed.")
        entry.removed_at = None
        entry.save(update_fields=["removed_at", "updated_at"])
        _commit_projections(entry.account)
        last = entry.revisions[-1] if entry.revisions else {}
        metadata = last.get("holding_metadata", {}) if "removed_at" in last else {}
        if metadata:
            Holding.objects.filter(account=entry.account, asset_id=entry.asset_id).update(**metadata)
    return entry


def _assert_holding_room(account: Account, adding: int) -> None:
    """Refuse a write that would take the member past their holdings cap."""
    if adding <= 0:
        return
    from accounts.limits import HOLDINGS_FULL, holding_count, limit

    cap = limit(account.user, "holdings")
    if holding_count(account.user) + adding > cap:
        raise LedgerError(HOLDINGS_FULL.format(n=cap))


@transaction.atomic
def set_orphan_holding(*, account: Account, asset: Asset, quantity) -> Holding:
    """Set quantity on a holding that has no ledger history."""
    if LedgerEntry.objects.filter(account=account, asset=asset).exists():
        raise LedgerError("This holding has ledger history; edit a buy/sell row instead.")
    qty = _decimal(quantity, "quantity", required=True, allow_zero=True)
    if not Holding.objects.filter(account=account, asset=asset).exists():
        _assert_holding_room(account, 1)
    holding, _ = Holding.objects.update_or_create(
        account=account, asset=asset, defaults={"quantity": qty}
    )
    return holding


def record_manual_price(asset: Asset, unit_price_tomans) -> None:
    """Persist an operator-entered unit price for a manual asset (no-op if none).

    Manual assets have no feed, so this Price row IS their price; every edit
    path that accepts a unit price writes it here so they cannot disagree.
    """
    if unit_price_tomans is None:
        return

    Price.objects.create(
        asset=asset,
        price=_decimal(unit_price_tomans, "unit_price_tomans", required=True),
        source="manual",
        price_unit=Price.Unit.IRT,
        price_unit_verified=True,
    )
    invalidate_prices_cache()
    # Committed inside a request transaction, possibly after a later-numbered
    # tick: max-id versioning alone could miss it.
    bump_price_epoch()


@transaction.atomic
def adjust_holding_quantity(*, user, account_id: int, holding_id: int, quantity, unit_price_tomans=None):
    """Apply a dashboard quantity correction through the ledger when history exists."""
    account = Account.objects.select_for_update().filter(pk=account_id, user=user).first()
    if account is None:
        raise LedgerError("Account not found.")
    holding = Holding.objects.select_for_update().filter(pk=holding_id, account=account).first()
    if holding is None:
        raise LedgerError("Holding not found.")
    target = _decimal(quantity, "quantity", required=True, allow_zero=True)
    entries_exist = LedgerEntry.objects.filter(
        account=account, asset=holding.asset
    ).exists()
    if not entries_exist:
        if holding.asset.is_manual and unit_price_tomans is not None:
            return update_manual_holding(
                holding, quantity=target, unit_price_tomans=unit_price_tomans
            )
        return set_orphan_holding(account=account, asset=holding.asset, quantity=target)

    current = holding.quantity
    delta = target - current
    if holding.asset.is_manual:
        record_manual_price(holding.asset, unit_price_tomans)
    if delta == 0:
        return holding
    kind = LedgerEntry.Kind.BUY if delta > 0 else LedgerEntry.Kind.SELL
    create_ledger_entry(
        account=account,
        kind=kind,
        asset=holding.asset,
        quantity=abs(delta),
        unit_price_tomans=unit_price_tomans,
        source="manual",
        note="Dashboard holding quantity correction",
    )
    if target == 0:
        holding.quantity = target
        return holding
    return Holding.objects.get(account=account, asset=holding.asset)


@transaction.atomic
def delete_orphan_holding(*, user, account_id: int, holding_id: int) -> LedgerEntry | None:
    holding = Holding.objects.select_for_update().get(
        pk=holding_id, account_id=account_id, account__user=user
    )
    if LedgerEntry.objects.filter(account_id=account_id, asset_id=holding.asset_id).exists():
        raise LedgerError("This holding has ledger history; remove a ledger row instead.")
    if not holding.quantity or holding.account.tracking_started_at is None:
        # Nothing is owned, or there is no baseline to date a preserved opening
        # at -- stamping one anywhere else would later restore as a second,
        # differently-dated opening and break TWR. Delete outright; no Undo.
        holding.delete()
        return None
    entry = LedgerEntry.objects.create(
        account=holding.account, asset=holding.asset,
        kind=LedgerEntry.Kind.OPENING_POSITION,
        quantity=holding.quantity, area_sqm=holding.area_sqm if holding.asset.is_house else None,
        mortgage_deduction_tomans=holding.mortgage_deduction_tomans if holding.asset.is_house else None,
        timestamp=holding.account.tracking_started_at,
        source="system", note="Existing position preserved before removal",
    )
    delete_ledger_entry(user=user, account_id=account_id, entry_id=entry.pk)
    return entry


def ledger_label(asset, nickname: str = "") -> str:
    """What to call an asset on the ledger.

    The owner's own nickname first, then the TICKER a stock is recognized by --
    `ensure_asset` stores the full company name in `name_fa`, which is not what
    anybody calls a share. Non-stock symbols (`IR_COIN_EMAMI`) are provider join
    keys, not names, so those rows keep the catalog name.

    Crypto is the one place the join key IS the name: the provider's coin feed
    carries no symbol field, so `ingest.provider_symbol` keys those rows on
    `name_en` and the Persian name lands in `name_fa`. A coin is known as
    Bitcoin, so it is labelled from the symbol the way a share is -- and the
    picker that offered it labels it the same way (format.js `catalogLabel`).
    """
    if asset.asset_class == Asset.AssetClass.CRYPTO:
        return nickname or asset.brs_symbol or asset.name or asset.key
    return (
        nickname
        or asset.tse_symbol
        or asset.name_fa
        or asset.name
        or asset.key
    )


def entry_value_tomans(entry) -> Decimal | None:
    """What one ledger row is worth, in Toman.

    `amount_tomans` is only ever STORED for the kinds that move money (trades and
    cash events), so every position a user merely declared -- a property mark, an
    opening position, a manual asset priced by hand -- printed a quantity and a
    price with an empty Value beside them, and a property printed its size and
    its price-per-sqm in the one Amount column. This is the derivation, once.

    A quantity x price product crosses the TSE Rial/Toman boundary, so it goes
    through the same helper the P&L column uses: divide the product, never the
    price.
    """

    if entry.amount_tomans is not None:
        return entry.amount_tomans
    asset = entry.asset if entry.asset_id else None
    if asset is None or entry.quantity is None:
        return None
    if asset.is_house:
        return _house_value(
            entry.quantity,
            area_sqm=entry.area_sqm if entry.area_sqm is not None else HOUSE_AREA_SQM,
        )
    if not entry.price_tomans:
        return None
    return holding_value_to_toman(asset, entry.quantity * entry.price_tomans)


def synthetic_position_rows(accounts, ledger_rows, prices: dict | None = None) -> list[dict]:
    """Holdings with no ledger history, shown as editable position rows.

    `prices` is the live map (`get_latest_prices()`, provider scale). Without it
    these rows carried a quantity and nothing else: a manual gold bar whose price
    the owner had typed in showed "—" for both its price and its value.
    """

    prices = prices or {}
    covered = {
        (entry.account_id, entry.asset_id)
        for entry in ledger_rows
        if entry.asset_id
    }
    rows = []
    holdings = (
        Holding.objects.filter(account__in=accounts).exclude(quantity_atomic=0)
        .select_related("asset", "account")
    )
    for holding in holdings:
        if (holding.account_id, holding.asset_id) in covered:
            continue
        price = prices.get(holding.asset.key)
        # A house is valued by its own formula and needs no quote; anything else
        # is worth nothing we can state until a price exists.
        value = (
            asset_value(holding, price)
            if holding.asset.is_house or price is not None
            else None
        )
        rows.append({
            "id": f"h-{holding.id}",
            "kind": "position",
            "is_synthetic": True,
            "holding_id": holding.id,
            "account_id": holding.account_id,
            "account_name": holding.account.name,
            "asset_key": holding.asset.key,
            "asset_name": holding.asset.name,
            "asset_name_fa": holding.asset.name_fa,
            "asset_symbol": holding.asset.tse_symbol or holding.asset.brs_symbol,
            "label": ledger_label(holding.asset, holding.display_name),
            "is_hidden": holding.is_hidden,
            "is_house": holding.asset.is_house,
            "area_sqm": str(holding.area_sqm) if holding.asset.is_house else None,
            "quantity": str(holding.quantity),
            "unit_price_tomans": None if price is None else str(price),
            "unit_price_currency": "rial" if is_tse_priced(holding.asset) else "toman",
            "amount_tomans": None,
            "value_tomans": None if value is None else str(value),
            "occurred_at": holding.updated_at.isoformat() if holding.updated_at else None,
            "source": "holding",
            "note": "",
            "external_id": "",
            "reversal_of": None,
            "created_at": holding.created_at.isoformat() if holding.created_at else None,
            "pnl_tomans": None,
            "pnl_kind": None,
        })
    return rows


def _commit_projections(account: Account) -> None:
    """Replay the ledger into holdings/cash, mapping replay errors to write errors."""
    try:
        rebuild_projections(account)
    except LedgerError as exc:
        text = str(exc).lower()
        if "negative cash" in text:
            raise LedgerError("Insufficient cash balance.") from exc
        if "negative holding" in text:
            raise LedgerError("Insufficient holding quantity.") from exc
        raise


def active_entries(accounts, *, kinds=None, asset_ids=None) -> list[LedgerEntry]:
    """Ledger rows that still affect projections (reversal pairs net out).

    A reversal and the row it reverses net to nothing, so both must go -- and
    dropping only the reversal (the easy half) leaves the original still
    counted, which is worse than doing nothing. That pairing was independently
    re-implemented in the projection replay, in performance's cash flows and in
    the per-asset cost basis; this is the one copy.

    `accounts` is one Account or an iterable of them.
    """
    if isinstance(accounts, Account):
        accounts = [accounts]
    queryset = LedgerEntry.objects.filter(account__in=list(accounts))
    if kinds is not None:
        queryset = queryset.filter(kind__in=list(kinds))
    if asset_ids is not None:
        queryset = queryset.filter(asset_id__in=list(asset_ids))
    entries = list(
        queryset.select_related("asset").order_by("timestamp", "pk")
    )
    reversed_ids = {entry.reversal_of_id for entry in entries if entry.reversal_of_id}
    return [
        entry
        for entry in entries
        if entry.reversal_of_id is None and entry.pk not in reversed_ids
    ]


def external_flows(accounts) -> list[tuple[LedgerEntry, int]]:
    """`(entry, +1 in / -1 out)` for money that crossed the portfolio's edge.

    A trade settles against the balance only once the portfolio tracks cash.
    Before that a sale's money leaves the total and a buy's arrives from outside
    it, exactly like a withdrawal and a deposit. The switch is per entry and in
    ledger order, the same rule `_projection_state` settles by, so no trade is
    ever both a cash movement and a flow.
    """
    signs = {
        LedgerEntry.Kind.DEPOSIT: 1,
        LedgerEntry.Kind.OPENING_CASH: 1,
        LedgerEntry.Kind.WITHDRAWAL: -1,
    }
    untracked = {LedgerEntry.Kind.BUY: 1, LedgerEntry.Kind.SELL: -1}
    settling, flows = set(), []
    for entry in active_entries(accounts):
        if entry.kind in CASH_KINDS:
            settling.add(entry.account_id)
        sign = signs.get(entry.kind)
        if sign is None and entry.account_id not in settling:
            sign = untracked.get(entry.kind)
        if sign is not None:
            flows.append((entry, sign))
    return flows


def _active_entries(account: Account) -> list[LedgerEntry]:
    return active_entries(account)


def _projection_state(account: Account) -> dict:
    holdings: dict[int, Decimal] = {}
    real_estate: dict[int, dict[str, Decimal]] = {}
    cash = Decimal("0")
    entries = _active_entries(account)
    # Derived, not read off the account: whether a portfolio settles trades
    # against a balance is a property of what is IN its ledger, and deriving it
    # here keeps the replay self-consistent no matter what the stored flag says.
    # `rebuild_projections` writes the answer back, exactly as it does for
    # `ledger_complete`.
    #
    # It starts where the cash history starts, rather than applying to the whole
    # ledger at once. Entries arrive in timestamp order, so a trade recorded
    # before any cash was declared stays a bare position even after a later
    # deposit turns tracking on -- otherwise recording your first deposit would
    # retroactively bill every past purchase against it and fail the replay for
    # insufficient funds.
    settling = False
    for entry in entries:
        if entry.kind in CASH_KINDS:
            settling = True
        qty = entry.quantity or Decimal("0")
        amount = entry.amount_tomans or Decimal("0")
        is_house_mark = (
            entry.asset_id
            and entry.asset
            and entry.asset.is_house
            and entry.kind in HOUSE_MARK_KINDS
        )
        if is_house_mark:
            # A house mark is a price, not a position: successive marks REPLACE
            # each other. Accumulating them would read a revaluation from 90 to
            # 100 million/sqm as a holding of 190. Entries arrive in timestamp
            # order, so the last mark seen is the one in force.
            holdings[entry.asset_id] = qty
        elif entry.kind in {
            LedgerEntry.Kind.OPENING_POSITION,
            LedgerEntry.Kind.BUY,
            LedgerEntry.Kind.RIGHTS_ISSUE,
        } and entry.asset_id:
            holdings[entry.asset_id] = holdings.get(entry.asset_id, Decimal("0")) + qty
        elif entry.kind == LedgerEntry.Kind.SELL and entry.asset_id:
            holdings[entry.asset_id] = holdings.get(entry.asset_id, Decimal("0")) - qty
        cash += _cash_delta(entry.kind, amount, reverse=False, track_cash=settling)
        if cash < 0:
            raise LedgerError(f"Ledger replay produced negative cash at entry {entry.pk}.")
        if entry.asset_id and holdings.get(entry.asset_id, Decimal("0")) < 0:
            raise LedgerError(
                f"Ledger replay produced negative holding quantity at entry {entry.pk}."
            )
        if is_house_mark:
            # Terms travel with the newest mark for the same reason.
            real_estate[entry.asset_id] = {
                "area_sqm": entry.area_sqm or HOUSE_AREA_SQM,
                "mortgage_deduction_tomans": (
                    entry.mortgage_deduction_tomans or Decimal("0")
                ),
            }
    return {
        "holdings": {
            asset_id: qty for asset_id, qty in holdings.items() if qty != 0
        },
        "cash": cash,
        "real_estate": real_estate,
        "track_cash": settling,
        "ledger_complete": any(
            entry.kind in {
                LedgerEntry.Kind.OPENING_CASH,
                LedgerEntry.Kind.OPENING_POSITION,
            }
            for entry in entries
        ),
    }


def compute_projections(account: Account) -> tuple[dict[int, Decimal], Decimal]:
    """Derive holding quantities and cash from the immutable ledger."""
    state = _projection_state(account)
    return state["holdings"], state["cash"]


@transaction.atomic
def rebuild_projections(account: Account, *, enforce_limits: bool = True) -> dict:
    """Rewrite Holding rows and cash_balance_tomans from the ledger."""
    account = Account.objects.select_for_update().get(pk=account.pk)
    state = _projection_state(account)
    expected_holdings = state["holdings"]
    expected_cash = state["cash"]
    managed_asset_ids = set(
        LedgerEntry.objects.filter(account=account, asset__isnull=False)
        .values_list("asset_id", flat=True)
    )

    Holding.objects.filter(account=account, asset_id__in=managed_asset_ids).exclude(
        asset_id__in=expected_holdings
    ).delete()
    # Every ledger path (trade, import, house mark, restore) lands here, so the
    # holdings cap is checked once, on rows this rebuild is about to ADD. A
    # member already over the cap can still sell, edit or remove.
    present = set(
        Holding.objects.filter(account=account, asset_id__in=expected_holdings)
        .values_list("asset_id", flat=True)
    )
    # `reconcile_ledger` turns it off: repairing drift restores rows the
    # ledger already says exist, and a cap must never block a repair.
    if enforce_limits:
        _assert_holding_room(account, len(set(expected_holdings) - present))
    for asset_id, quantity in expected_holdings.items():
        defaults = {"quantity": quantity}
        defaults.update(state["real_estate"].get(asset_id, {}))
        Holding.objects.update_or_create(
            account=account, asset_id=asset_id, defaults=defaults
        )

    account.cash_balance_tomans = expected_cash
    account.ledger_complete = state["ledger_complete"]
    account.track_cash = state["track_cash"]
    account.save(
        update_fields=[
            "cash_balance_tomans", "ledger_complete", "track_cash", "updated_at",
        ]
    )
    # Only the rows this function minted. Scoping the reap to `asset__isnull`
    # instead reached every secured debt on the account, so a user's own
    # mortgage — which names the house by definition — was erased by the next
    # buy, sell or deposit that triggered a replay.
    Liability.objects.filter(account=account, derived=True).delete()
    for asset_id, data in state["real_estate"].items():
        mortgage_val = data.get("mortgage_deduction_tomans", Decimal("0"))
        if mortgage_val > 0:
            a_obj = Asset.objects.get(pk=asset_id)
            Liability.objects.create(
                account=account,
                asset=a_obj,
                label=f"Mortgage ({a_obj.name})",
                kind=Liability.Kind.SECURED_DEBT,
                amount_tomans=mortgage_val,
                derived=True,
            )
    return {
        "account_id": account.id,
        "cash_balance_tomans": str(expected_cash),
        "holdings": {
            str(asset_id): str(qty) for asset_id, qty in expected_holdings.items()
        },
    }


def projection_drift(account: Account) -> list[dict]:
    """Return differences between stored projections and a ledger replay."""
    state = _projection_state(account)
    expected_holdings = state["holdings"]
    expected_cash = state["cash"]
    drifts: list[dict] = []

    stored_cash = account.cash_balance_tomans or Decimal("0")
    if round(stored_cash, 6) != round(expected_cash, 6):
        drifts.append({
            "kind": "cash",
            "stored": str(stored_cash),
            "ledger": str(expected_cash),
        })

    managed_asset_ids = set(
        LedgerEntry.objects.filter(account=account, asset__isnull=False)
        .values_list("asset_id", flat=True)
    )
    stored_rows = {
        h.asset_id: h
        for h in Holding.objects.filter(account=account, asset_id__in=managed_asset_ids)
    }
    stored = {asset_id: holding.quantity for asset_id, holding in stored_rows.items()}
    for asset_id in set(stored) | set(expected_holdings):
        s_qty = stored.get(asset_id, Decimal("0"))
        e_qty = expected_holdings.get(asset_id, Decimal("0"))
        if round(s_qty, 6) != round(e_qty, 6):
            drifts.append({
                "kind": "holding",
                "asset_id": asset_id,
                "stored": str(s_qty),
                "ledger": str(e_qty),
            })
    for asset_id, terms in state["real_estate"].items():
        holding = stored_rows.get(asset_id)
        if not holding:
            continue
        for field, expected in terms.items():
            stored_value = getattr(holding, field)
            if stored_value != expected:
                drifts.append({
                    "kind": field,
                    "asset_id": asset_id,
                    "stored": str(stored_value),
                    "ledger": str(expected),
                })
    if account.ledger_complete != state["ledger_complete"]:
        drifts.append({
            "kind": "ledger_complete",
            "stored": account.ledger_complete,
            "ledger": state["ledger_complete"],
        })
    if account.track_cash != state["track_cash"]:
        drifts.append({
            "kind": "track_cash",
            "stored": account.track_cash,
            "ledger": state["track_cash"],
        })
    return drifts


@transaction.atomic
def replace_ledger_entry(
    *, user, account_id: int, entry_id: int, quantity,
    area_sqm=None, mortgage_deduction_tomans=None, cost_basis_tomans=None
) -> LedgerEntry:
    original = (
        # `of=("self",)`: the user join would otherwise lock the account row
        # too, ahead of the pk-ordered account lock, and two opposite moves
        # would deadlock.
        LedgerEntry.objects.select_for_update(of=("self",))
        .get(pk=entry_id, account_id=account_id, account__user=user)
    )
    if original.kind != LedgerEntry.Kind.OPENING_POSITION:
        raise LedgerError("Only opening positions can be replaced.")
    reverse_ledger_entry(
        user=user, account_id=account_id, entry_id=original.pk
    )
    return create_ledger_entry(
        account=original.account,
        kind=original.kind,
        asset=original.asset,
        quantity=quantity,
        area_sqm=area_sqm,
        mortgage_deduction_tomans=mortgage_deduction_tomans,
        # Carried forward unless the caller states a new one. A replacement is
        # a correction to the POSITION, and correcting how much you own is not
        # a claim about what you paid -- dropping the basis here would make a
        # quantity fix silently erase the purchase price.
        cost_basis_tomans=(
            cost_basis_tomans
            if cost_basis_tomans is not None
            else original.cost_basis_tomans
        ),
        occurred_at=original.timestamp,
        source="system",
        note=f"Replacement for ledger entry {original.pk}",
    )


@transaction.atomic
def update_manual_holding(
    holding: Holding,
    *,
    quantity,
    unit_price_tomans=None,
) -> Holding:
    """Update quantity and optional unit price for a manual (non-house) asset."""
    if not holding.asset.is_manual or holding.asset.is_house:
        raise LedgerError("Only manual non-house assets support this update.")
    qty = _decimal(quantity, "quantity", required=True, allow_zero=True)
    holding.quantity = qty
    holding.save(update_fields=["quantity", "updated_at"])
    record_manual_price(holding.asset, unit_price_tomans)
    return holding


@transaction.atomic
def record_house_mark(
    *,
    user,
    account_id: int,
    asset,
    quantity,
    area_sqm=None,
    mortgage_deduction_tomans=None,
    cost_basis_tomans=None,
    occurred_at=None,
) -> LedgerEntry:
    """Append a dated valuation mark for a house.

    Revaluing real estate used to REPLACE the single opening entry, so the
    house carried one price across all of history: its appreciation never
    reached the net-worth chart, and today's price was baked into the opening
    balance, understating TWR. Each revaluation is now its own dated event, and
    `timeline.house_marks_as_of` reads whichever mark was in force.

    The first mark for an account is still the OPENING_POSITION, so the opening
    baseline keeps its existing meaning.

    Which kind to write is an ACCOUNT-level question, not an asset-level one.
    Every opening entry defines the account's baseline and they must all carry
    `tracking_started_at` (create_ledger_entry enforces that, and TWR depends on
    it). Deciding purely on "does this asset have an opening yet" therefore blew
    up the moment a portfolio held more than one property, or gained its first
    property after tracking had already begun: the new opening was stamped
    `now`, the guard rejected it, and the resulting LedgerError surfaced as a
    500 on the holdings screen. A property entered after the baseline is set is
    a dated mark instead -- which `_projection_state` already treats identically
    to an opening for a house, so the holding and its terms come out the same.
    """
    account = Account.objects.select_for_update().get(pk=account_id, user=user)
    has_opening = LedgerEntry.objects.filter(
        account=account,
        asset=asset,
        kind=LedgerEntry.Kind.OPENING_POSITION,
        reversal_of__isnull=True,
        reversed_by__isnull=True,
    ).exists()
    when = occurred_at or timezone.now()
    baseline = account.tracking_started_at
    can_open = not has_opening and (baseline is None or baseline == when)
    kind = (
        LedgerEntry.Kind.OPENING_POSITION
        if can_open
        else LedgerEntry.Kind.VALUATION_MARK
    )
    if when > timezone.now():
        raise LedgerError("A valuation mark cannot be dated in the future.")
    return create_ledger_entry(
        account=account,
        kind=kind,
        asset=asset,
        quantity=quantity,
        area_sqm=area_sqm,
        mortgage_deduction_tomans=mortgage_deduction_tomans,
        # A property bought at 24 a meter and worth 60 today needs both numbers
        # on the row: `quantity` is the mark, this is the purchase price. Both
        # are millions of Toman per square meter (HOUSE_PRICE_SCALE).
        cost_basis_tomans=cost_basis_tomans,
        occurred_at=when,
        source="manual",
    )


def _apply_house_to_snapshots(account, asset, *, before, sign) -> int:
    """Add (`sign=+1`) or remove (`sign=-1`) a house's mark value from snapshots.

    Stored totals are a photograph of the book at fetch time. A years-ago
    purchase entered today was missing from every photograph, which is the
    cliff on add-day. Points stamped at or after `before` already include the
    holding and must not be touched.

    There is no marker on `Snapshot` recording that a house was folded in, so
    this is NOT idempotent in either direction and `before` is the only thing
    standing between a correct history and a silently doubled one. The trap that
    actually fired: synthetic gap-fill rows (`is_estimated=True`) were generated
    by valuing the THEN-CURRENT holdings, so they already contain every house
    whose Holding row existed when the gap-fill ran -- even for dates long
    before the property was bought. Adding such a house again double-counts it
    across the entire invented history, which is what `sign=-1` exists to undo.
    """

    before = before or timezone.now()
    key = asset.key
    updated = 0
    qs = (
        Snapshot.objects.filter(user_id=account.user_id, timestamp__lt=before)
        .filter(Q(account=account) | Q(account__isnull=True))
        .order_by("timestamp")
    )
    for snap in qs.iterator():
        qty = house_marks_as_of(account, snap.timestamp).get(key)
        if not qty:
            continue
        area = house_area_as_of(account, snap.timestamp).get(key)
        delta = _house_value(qty, area_sqm=area if area is not None else HOUSE_AREA_SQM)
        snap.total_value_tomans = (snap.total_value_tomans or 0) + sign * delta
        snap.save(update_fields=["total_value_tomans"])
        updated += 1
    return updated


def backfill_house_into_snapshots(account, asset, *, before=None) -> int:
    """Add this house's mark-accurate value to snapshots taken before it existed."""
    return _apply_house_to_snapshots(account, asset, before=before, sign=1)


def remove_house_from_snapshots(account, asset, *, before=None) -> int:
    """Exact inverse of `backfill_house_into_snapshots`, for undoing one that
    should not have run -- e.g. against synthetic rows that already held it."""
    return _apply_house_to_snapshots(account, asset, before=before, sign=-1)


@transaction.atomic
def retire_house(*, user, account_id: int, holding: Holding) -> None:
    """Remove a property by reversing every mark that states its value.

    Deleting a property was expressed as "reverse its opening entry", which only
    held while a property had exactly one entry. Revaluation gave it many, and
    the replay rebuilds a house from whichever mark is still live -- so reversing
    the opening alone left the later marks standing and the property came back on
    the next projection. Reverse the whole series.
    """
    account = Account.objects.select_for_update().get(pk=account_id, user=user)
    marks = [
        entry
        for entry in _active_entries(account)
        if entry.asset_id == holding.asset_id and entry.kind in HOUSE_MARK_KINDS
    ]
    if not marks:
        # A holding that predates the ledger has nothing to reverse yet; mint its
        # baseline first so the deletion is recorded like any other.
        marks = [house_ledger_entry(holding)]
    for mark in marks:
        reverse_ledger_entry(user=user, account_id=account_id, entry_id=mark.pk)


@transaction.atomic
def house_ledger_entry(holding: Holding) -> LedgerEntry:
    entry = (
        LedgerEntry.objects.filter(
            account=holding.account,
            asset=holding.asset,
            kind=LedgerEntry.Kind.OPENING_POSITION,
            reversal_of__isnull=True,
            reversed_by__isnull=True,
        )
        .order_by("timestamp", "pk")
        .first()
    )
    if entry:
        return entry
    account = Account.objects.select_for_update().get(pk=holding.account_id)
    values = {
        "asset": holding.asset,
        "quantity": holding.quantity,
        "area_sqm": holding.area_sqm,
        "mortgage_deduction_tomans": holding.mortgage_deduction_tomans,
    }
    holding.delete()
    return create_ledger_entry(
        account=account,
        kind=LedgerEntry.Kind.OPENING_POSITION,
        occurred_at=account.tracking_started_at or timezone.now(),
        source="system",
        note="Real-estate baseline migrated to ledger",
        **values,
    )


class PriceResolutionError(Exception):
    def __init__(self, message, field="price_tomans"):
        super().__init__(message)
        self.field = field


def _jalali_date(when) -> str:
    """The Tehran trading day `when` falls on.

    `when.date()` alone is the UTC day: a trade the wizard dated 15 Mehr is
    stored as Tehran midnight, 20:30 UTC on the 14th, and was priced at the 14th's
    close -- every backdated trade booked at the session before the one chosen.
    """
    from marketdata.jalali import from_gregorian, tehran_day

    try:
        day = tehran_day(when) if timezone.is_aware(when) else when.date()
        return from_gregorian(day)
    except Exception as exc:
        raise PriceResolutionError(
            "Could not convert to Jalali date.", field="timestamp"
        ) from exc


def _latest_live_price(asset: Asset) -> Decimal | None:
    """Newest live row for `asset`, in the unit a ledger entry stores.

    New foreign-seed ticks are converted from their declared provider unit
    before storage. Older rows marked UNKNOWN may be Tether, dollars, or even
    Toman from Wallex; refuse them rather than applying an assumed cash-USD
    rate. TSE rows remain Rial and valuation divides their value by ten.
    """

    from .returns import USD_QUOTED_KEYS

    row = Price.objects.filter(asset=asset).order_by("-fetched_at").first()
    if not row or row.price <= 0:
        return None
    price = Decimal(str(row.price))
    if asset.key in USD_QUOTED_KEYS:
        return price if row.price_unit == Price.Unit.IRT and row.price_unit_verified else None
    return price


def _live_price_fetched_today(asset: Asset) -> Decimal | None:
    """The live price, but only if it was actually observed today.

    "Today" rather than the 5-minute freshness bar on purpose: with the market
    shut, the last tick of the session is the right price for a trade dated
    today, and it is hours old by design. A price from a previous day is not --
    that is a dead feed, and the warehouse close is the better answer.
    """

    row = (
        Price.objects.filter(positive_price_q(), asset=asset)
        .order_by("-fetched_at")
        .first()
    )
    if row is None or _jalali_date(row.fetched_at) != _jalali_date(timezone.now()):
        return None
    return _latest_live_price(asset)


def _daily_bar_or_live_price(asset: Asset, j_date: str) -> Decimal:
    """Last resort for a dated price: the distilled daily bar, then the newest
    live row.

    Crypto, commodities, ETF NAV, indexes and derivatives have no provider
    history endpoint at all -- `MarketDailyBar` is their only close series, so
    without this an opening trade on one of them fails outright the moment its
    live row is missing. The bar is distilled from the same provider field the
    live price is read from, so both sides of this fallback share a unit.
    """
    from marketdata.calendars import market_for_asset, sessions_between

    # Converted, not raw. This is the only branch that turns a bar into DURABLE
    # user data -- `LedgerEntry.price_tomans` -- and it used to return the
    # provider's number verbatim, so a crypto buy saved with the price field
    # blank persisted dollars as Toman. Same reader the valuations use.
    bars = daily_bar_price([asset], as_of=j_date, latest_only=True)
    if bars:
        _symbol, bar_date, price = max(bars, key=lambda row: row[1])
        if sessions_between(
            bar_date, j_date, market=market_for_asset(asset)
        ) <= MAX_FORWARD_FILL_SESSIONS:
            return price
    price = (
        _live_price_fetched_today(asset)
        if j_date == _jalali_date(timezone.now())
        else None
    )
    if price is None:
        raise PriceResolutionError(
            "Price omitted and no historical price found for this date."
        )
    return price


def assert_not_before_history(asset: Asset, when) -> None:

    if asset.is_manual or asset.is_house:
        return
    j_date = _jalali_date(when)
    if asset.asset_class == Asset.AssetClass.STOCK and asset.tse_symbol:
        first = (
            MarketCandle.objects.filter(symbol=asset.tse_symbol, timeframe="1d_unadj")
            .order_by("date_time")
            .first()
        )
        if first and j_date < first.date_time.split(" ")[0]:
            raise PriceResolutionError(
                f"Date is before the earliest available price date ({first.date_time}).",
                field="timestamp",
            )
    elif (
        asset.asset_class
        in (Asset.AssetClass.GOLD, Asset.AssetClass.CASH, Asset.AssetClass.CRYPTO)
        and asset.brs_symbol
    ):
        first = (
            GoldCurrencyHistory.objects.filter(symbol=asset.brs_symbol)
            .order_by("date")
            .first()
        )
        if first and j_date < first.date:
            raise PriceResolutionError(
                f"Date is before the earliest available price date ({first.date}).",
                field="timestamp",
            )


def resolve_historical_price(asset: Asset, when) -> Decimal:
    """Warehouse close on `when`, else latest live Price. Raises if none."""
    from marketdata.calendars import market_for_asset, sessions_between

    assert_not_before_history(asset, when)
    if asset.is_manual or asset.is_house:
        price = _latest_live_price(asset)
        if price is None:
            raise PriceResolutionError(
                "Price omitted and no historical price found for this date."
            )
        return price

    j_date = _jalali_date(when)
    # Today has no close yet. The warehouse backfills a session after the bell,
    # so asking it for today's price answers with YESTERDAY's -- and the wizard
    # promises "the market price" while the dashboard, a second later, values the
    # new holding at the live one. That is the coin booked at 30,000,000 and
    # shown at 31,000,000: a cost basis that is wrong the moment it is written,
    # and a phantom gain on a position bought seconds ago. Between the bell and
    # the backfill the last live tick IS the price, which is the rule the
    # valuation paths already follow. Only for a price fetched today, so a dead
    # feed still falls through to the warehouse rather than booking a stale tick.
    if j_date == _jalali_date(timezone.now()):
        live = _live_price_fetched_today(asset)
        if live is not None:
            return live

    if asset.asset_class == Asset.AssetClass.STOCK and asset.tse_symbol:
        rejections = {
            day for _symbol, day in rejected_pairs(
                [asset.tse_symbol], STOCK_SERIES_ENDPOINTS
            )
        }
        candle = MarketCandle.objects.filter(
            symbol=asset.tse_symbol,
            timeframe="1d_unadj",
            date_time__startswith=j_date,
        ).exclude(date_time__in=rejections | {f"{day} 00:00:00" for day in rejections}).first()
        if not candle:
            candle = (
                MarketCandle.objects.filter(
                    symbol=asset.tse_symbol,
                    timeframe="1d_unadj",
                    date_time__lte=j_date + " 23:59:59",
                )
                .exclude(date_time__in=rejections | {f"{day} 00:00:00" for day in rejections})
                .order_by("-date_time")
                .first()
            )
        if (
            candle
            and candle.close_price > 0
            and sessions_between(
                candle.date_time[:10], j_date, market=market_for_asset(asset)
            ) <= MAX_FORWARD_FILL_SESSIONS
        ):
            return Decimal(str(candle.close_price))
        return _daily_bar_or_live_price(asset, j_date)

    if (
        asset.asset_class
        in (Asset.AssetClass.GOLD, Asset.AssetClass.CASH, Asset.AssetClass.CRYPTO)
        and asset.brs_symbol
    ):
        rejections = {
            day for _symbol, day in rejected_pairs(
                [asset.brs_symbol], BRS_SERIES_ENDPOINTS
            )
        }
        history = GoldCurrencyHistory.objects.filter(
            symbol=asset.brs_symbol, date=j_date
        ).exclude(date__in=rejections).first()
        if not history:
            history = (
                GoldCurrencyHistory.objects.filter(
                    symbol=asset.brs_symbol, date__lte=j_date
                )
                .exclude(date__in=rejections)
                .order_by("-date")
                .first()
            )
        if (
            history
            and history.close_price > 0
            and sessions_between(
                history.date, j_date, market=market_for_asset(asset)
            ) <= MAX_FORWARD_FILL_SESSIONS
        ):
            # Shared helper, not a fourth copy: this branch writes a durable
            # `LedgerEntry.price_tomans`, so a divergent answer here becomes
            # permanent rather than merely displayed.
            from marketdata.currency import requires_declared_unit

            converted = Decimal("0")
            if history.unit or not requires_declared_unit(asset):
                cash_rates, tether_rates = toman_rate_tables(
                    [history.unit], [history.date],
                )
                converted = to_toman(
                    asset.brs_symbol, history.close_price, history.unit,
                    **toman_rate_kwargs(
                        history.unit, history.date, cash_rates, tether_rates,
                    ),
                )
            if converted > 0:
                return Decimal(str(converted))
        return _daily_bar_or_live_price(asset, j_date)

    return _daily_bar_or_live_price(asset, j_date)


def entry_pnl_map(entries, prices: dict) -> dict[int, dict]:
    """Map ledger pk -> {pnl_tomans, pnl_kind}. Unknown stays null, never 0."""

    result = {
        entry.pk: {"pnl_tomans": None, "pnl_kind": None} for entry in entries
    }
    reversed_ids = {entry.reversal_of_id for entry in entries if entry.reversal_of_id}
    lots: dict[int, deque] = defaultdict(deque)

    ordered = sorted(entries, key=lambda entry: (entry.timestamp, entry.pk))
    for entry in ordered:
        if entry.reversal_of_id or entry.pk in reversed_ids:
            continue
        if not entry.asset_id or (entry.asset and entry.asset.is_house):
            continue
        qty = Decimal(entry.quantity or 0)
        price = entry.price_tomans
        if entry.kind in {
            LedgerEntry.Kind.OPENING_POSITION,
            LedgerEntry.Kind.BUY,
        }:
            lots[entry.asset_id].append({
                "id": entry.pk,
                "key": entry.asset.key,
                "asset": entry.asset,
                "remaining": qty,
                "price": price,
            })
        elif entry.kind == LedgerEntry.Kind.SELL:
            remaining = qty
            realized = Decimal("0")
            known = price is not None and price > 0
            while remaining > 0 and lots[entry.asset_id]:
                lot = lots[entry.asset_id][0]
                take = min(lot["remaining"], remaining)
                lot_price = lot["price"]
                if lot_price is None or lot_price <= 0:
                    known = False
                elif known:
                    realized += take * (price - lot_price)
                lot["remaining"] -= take
                remaining -= take
                if lot["remaining"] == 0:
                    lots[entry.asset_id].popleft()
            if remaining > 0:
                known = False
            if known:
                # quantity x price-delta: a product, so it crosses the same
                # Rial/Toman boundary `_position_metrics` already converts.
                # Leaving it raw made the Ledger page and the Performance page
                # report the same position's P&L ten-fold apart.
                result[entry.pk] = {
                    "pnl_tomans": str(holding_value_to_toman(entry.asset, realized)),
                    "pnl_kind": "realized",
                }

    for queue in lots.values():
        for lot in queue:
            if lot["remaining"] <= 0:
                continue
            lot_price = lot["price"]
            current = Decimal(str(prices.get(lot["key"], 0) or 0))
            if lot_price is None or lot_price <= 0 or current <= 0:
                continue
            result[lot["id"]] = {
                "pnl_tomans": str(
                    holding_value_to_toman(
                        lot["asset"], lot["remaining"] * (current - lot_price)
                    )
                ),
                "pnl_kind": "unrealized",
            }
    return result
