"""Local only: a year of made-up history that ends at the seeded demo prices."""
import datetime as dt, math, random
from decimal import Decimal
from django.utils import timezone
from marketdata.jalali import from_gregorian, tehran_day
from marketdata.models import *
from portfolio.models import *
from accounts.models import User
today=tehran_day(); N=430
TSE={5,6,0,1,2}; DESK=TSE|{3}; ALL=set(range(7))
def path(seed,end,year,vol,days,last=0.0):
    """Ends at `end`; `year` growth over 365 days; `last` move on the last step."""
    rng=random.Random(seed); n=len(days); w=[0.0]
    for _ in range(n-1): w.append(w[-1]+rng.gauss(0,vol))
    out=[]
    span=(days[-1]-days[0]).days
    for i,d in enumerate(days):
        t=(d-days[0]).days/span
        bridge=w[i]-w[-1]*t
        out.append(end*math.exp(-math.log(1+year)*(1-t)*span/365+bridge))
    out[-1]=end
    if last: out[-2]=end/(1+last)
    return out
def days(wk,until): return [until-dt.timedelta(days=k) for k in range(N,-1,-1) if (until-dt.timedelta(days=k)).weekday() in wk]
for m in (MarketCandle,GoldCurrencyHistory,MarketIndexData,Price,Snapshot,Liability): m.objects.all().delete()
now=timezone.now()
new=[("foolad","Foolad","فولاد","Stock","فولاد"),("shasta","Shasta","شستا","Stock","شستا"),("khodro","Khodro","خودرو","Stock","خودرو")]
for k,n,f,c,t in new: Asset.objects.get_or_create(key="tse_"+k,defaults=dict(name=n,name_fa=f,asset_class=c,tse_symbol=t,is_active=True))
A={a.key:a for a in Asset.objects.all()}
price={"emami_coin":176000000,"half_coin":92800000,"quarter_coin":52900000,"one_gram_coin":26100000,"gold_18k_gram":17600000,"kama_stock":1780,
 "usd_cash":118500,"euro_cash":138900,"usdt_irt":118900,"tse_foolad":6120,"tse_shasta":1454,"tse_khodro":3310}
spec={"emami_coin":(.58,.011,-.006),"half_coin":(.5,.011,.004),"quarter_coin":(.42,.011,.009),"one_gram_coin":(.35,.01,0.0),"gold_18k_gram":(.62,.010,-.004),
 "usd_cash":(.41,.007,.003),"euro_cash":(.47,.007,.005),"usdt_irt":(.4,.007,.002),"kama_stock":(-.12,.017,.028),"tse_foolad":(.64,.016,.017),"tse_shasta":(.21,.016,-.021),"tse_khodro":(.05,.02,-.034)}
series={}
for i,(k,p) in enumerate(price.items()):
    a=A[k]; y,v,l=spec[k]
    if a.tse_symbol:
        ds=days(TSE,today); ps=path(i,p,y,v,ds,l)
        MarketCandle.objects.bulk_create([MarketCandle(symbol=a.tse_symbol,timeframe="1d_adj",date_time=from_gregorian(d),open_price=round(x),high_price=round(x),low_price=round(x),close_price=round(x),volume=10**6) for d,x in zip(ds,ps)])
        MarketCandle.objects.bulk_create([MarketCandle(symbol=a.tse_symbol,timeframe="1d",date_time=from_gregorian(d),open_price=round(x),high_price=round(x),low_price=round(x),close_price=round(x),volume=10**6) for d,x in zip(ds,ps)])
    else:
        ds=days(ALL if k.startswith("usd") or k=="gold_18k_gram" else DESK,today); ps=path(i,p,y,v,ds,l)
        GoldCurrencyHistory.objects.bulk_create([GoldCurrencyHistory(symbol=a.brs_symbol,date=from_gregorian(d),unit="تومان",open_price=round(x),high_price=round(x),low_price=round(x),close_price=round(x)) for d,x in zip(ds[:-1],ps[:-1])])
    series[k]=dict(zip(ds,ps))
    row=Price.objects.create(asset=a,price=p,source="API",price_unit_verified=True,price_unit="IRR" if a.tse_symbol else "IRT")
ds=days(TSE,today)
MarketIndexData.objects.bulk_create([MarketIndexData(date=from_gregorian(d),time="12:30:00",index_overall=x) for d,x in zip(ds,path(99,3612000,.36,.011,ds,.008))])
SymbolIntegrity.objects.all().delete()
def setup(email,hold,house,loan,cash):
    u=User.objects.get(email=email); acc=u.accounts.first()
    acc.holdings.all().delete(); LedgerEntry.objects.filter(account=acc).delete()
    from portfolio.services.ledger import create_ledger_entry
    began=now-dt.timedelta(days=400); Account.objects.filter(pk=acc.pk).update(created_at=began,tracking_started_at=None,cash_balance_tomans=0); acc.refresh_from_db()
    if cash: create_ledger_entry(account=acc,kind="opening_cash",amount_tomans=str(cash),occurred_at=began,source="system",note="demo")
    for k,q in hold.items():
        create_ledger_entry(account=acc,kind="opening_position",asset=A[k],quantity=q,occurred_at=began,source="system",note="demo")
    if house:
        Holding.objects.create(account=acc,asset=A["house_asset"],price_per_sqm_tomans=62000000,area_sqm=75)
        Holding.objects.filter(account=acc,asset=A["house_asset"]).update(updated_at=now-dt.timedelta(days=120))
    if loan: Liability.objects.create(account=acc,label="وام مسکن",kind="other",amount_tomans=loan)
    acc.refresh_from_db()
    def at(k,d):
        s=series[k]
        while d not in s: d-=dt.timedelta(days=1)
        return s[d]
    fixed=float(cash)+(62000000*75 if house else 0)-(loan or 0)
    rows=[]
    for back in range(380,0,-1):
        d=today-dt.timedelta(days=back)
        tot=fixed+sum(float(q)*at(k,d)*(.1 if A[k].tse_symbol else 1) for k,q in hold.items())
        for ac in (None,acc):
            rows.append(Snapshot(user=u,account=ac,day=d,total_value_tomans=round(tot),timestamp=dt.datetime.combine(d,dt.time(20),tzinfo=dt.timezone.utc)))
    Snapshot.objects.bulk_create(rows)
setup("demopro@portfolio.local",{"emami_coin":5,"quarter_coin":8,"one_gram_coin":4,"gold_18k_gram":40,"kama_stock":1000000,"tse_foolad":700000,"tse_shasta":1500000,"tse_khodro":500000,"usd_cash":3000,"euro_cash":1200},True,900000000,400000000)
setup("demofree@portfolio.local",{"gold_18k_gram":10},False,None,0)
print("ok", today, Price.objects.count())

from django.utils import timezone as _t
f=User._meta.get_field('email_confirmed_at'); User.objects.update(**{'email_confirmed_at': True if f.get_internal_type()=='BooleanField' else _t.now()})
