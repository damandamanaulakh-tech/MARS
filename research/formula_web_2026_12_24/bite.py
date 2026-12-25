"""Does check_all bite? Let the buy day's own bar into every reading (a deliberate look-ahead) and expect faults."""
import pandas as pd

from formula_web import core

real = core.Ctx.cut


def leaky(self, ticker, day, tail=0):
    return real(self, ticker, pd.Timestamp(day) + pd.Timedelta(days=1), tail)


core.Ctx.cut = leaky
import check_all  # noqa: E402

ok = check_all.main(2)
print("THE CHECK BITES" if not ok else "THE CHECK DID NOT NOTICE A LOOK-AHEAD")
