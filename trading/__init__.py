"""Live paper-trading module with AM 07 scoring (10 components, full weights)."""
from .nse_holidays import install as _install_holidays

_install_holidays()      # NSE's holiday lists after 2026: see nse_holidays.py
