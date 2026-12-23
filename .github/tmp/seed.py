import random, datetime as dt, jdatetime
from portfolio.models import Asset
from marketdata.models import GoldCurrencyHistory
random.seed(1); rows=[]; today=dt.date.today()
for a in Asset.objects.filter(is_active=True).exclude(brs_symbol="").exclude(brs_symbol=None)[:25]:
    p=1e6*random.uniform(1,50)
    for d in range(560,0,-1):
        day=today-dt.timedelta(days=d)
        if day.weekday() in (3,4): continue
        p*=1+random.gauss(.0008,.012)
        rows.append(GoldCurrencyHistory(symbol=a.brs_symbol,date=jdatetime.date.fromgregorian(date=day).strftime("%Y-%m-%d"),open_price=p,high_price=p*1.01,low_price=p*.99,close_price=p))
GoldCurrencyHistory.objects.bulk_create(rows, ignore_conflicts=True); print("history rows",len(rows))
from accounts.models import User
f=next(f.name for f in User._meta.fields if "confirm" in f.name)
from django.utils import timezone as tz
User.objects.update(**{f: tz.now() if "At" in type(User._meta.get_field(f)).__name__ or "Date" in type(User._meta.get_field(f)).__name__ else True}); print("confirmed via", f)
