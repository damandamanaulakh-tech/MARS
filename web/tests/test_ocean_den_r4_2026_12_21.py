"""Second review of S41: the MARS Den described Ocean's danger veto (R4) as
running only the price tripwires. Since S41 it also runs the sector and index
tripwires, and the owner's 21 Dec rule ("Buy and record why") applies."""
from trading.config import Config
from web.routes import den_routes


def test_the_den_r4_rule_names_the_panel_tripwires_and_the_owners_rule():
    rails = {r["id"]: r for r in den_routes._ocean_block(Config())["rails"]}
    rule = rails["R4"]["rule"]
    assert "do not run" not in rule
    assert "sector-contagion" in rule and "index-overlay" in rule
    assert "Buy and record why" in rule
