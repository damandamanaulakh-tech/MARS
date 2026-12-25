"""Live paper-trading module with AM 07 scoring (10 components, full weights)."""
from .nse_holidays import install as _install_holidays

# NSE's holiday lists after 2026: see nse_holidays.py. A program that starts
# threads imports `trading` before it does: two threads that each load a
# different part of the package first can make one import fail.
_install_holidays()
