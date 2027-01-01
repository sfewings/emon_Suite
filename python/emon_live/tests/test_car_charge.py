"""op car_charge: which car is on a charger, from its power (emon_feed.CarCharge), through
the derived engine. The levels and shapes are those recorded on the Main charger."""

import os
import time

import pytest

import derived as dv

from pyemonlib import emon_feed

MAIN, OFFICE = "Power board / Car", "Car from office plug / Car from office"
SHANNSTAINABLE = os.path.join(os.path.dirname(__file__), "..", "..", "..", "provisioning",
                              "shannstainable", "emon-ui", "derived.yml")


@pytest.fixture(autouse=True)
def perth(monkeypatch):
    monkeypatch.setenv("TZ", "Australia/Perth")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def d():
    return dv.load(SHANNSTAINABLE)


def local(d, h=0, mi=0, s=0):
    return time.mktime((2026, 12, d, h, mi, s, 0, 0, -1))


def flat(t0, minutes, w, step=10):
    return [(t0 + i * step, w) for i in range(int(minutes * 60 / step))]


def leaf(t0, minutes, step=10):
    """Full power, then away in seconds."""
    end = t0 + minutes * 60
    return flat(t0, minutes, 2415.0, step) + [(end, 1113.0), (end + step, 234.0), (end + 2 * step, 82.0)]


def outlander(t0, minutes, step=10):
    """Full power, then a taper of 40 minutes."""
    end, out, w = t0 + minutes * 60, flat(t0, minutes, 2253.0, step), 2200.0
    for i in range(int(2400 / step)):
        out.append((end + i * step, w))
        w *= 0.06 ** (step / 2400.0)
    return out


def idle(t0, minutes):
    return flat(t0, minutes, 2.0, 30)


def feed(d, samples, name=MAIN):
    latest = {}
    for t, w in samples:
        for r in d.on_value(name, w, t):
            latest[r.key] = r.value
    return latest


@pytest.mark.parametrize("name,charger", [(MAIN, "chargermain"), (OFFICE, "chargeroffice")])
@pytest.mark.parametrize("step", [2, 30])
def test_each_car_is_told_by_its_level_on_either_charger(d, name, charger, step):
    got = feed(d, leaf(local(5, 8), 60, step), name)
    assert got[f"derived/{charger}/leaf/today"] == pytest.approx(2415, rel=0.02)
    assert got[f"derived/{charger}/outlander/today"] == 0
    got = feed(d, idle(local(5, 9, 5), 20) + outlander(local(5, 10), 60, step), name)
    assert got[f"derived/{charger}/outlander/today"] == pytest.approx(2253 + 500, rel=0.05)
    assert got[f"derived/{charger}/leaf/today"] == pytest.approx(2415, rel=0.02), "the taper is not the Leaf's"
    assert got["derived/car/outlander/today"] == got[f"derived/{charger}/outlander/today"]


def test_charging_names_the_car_once_its_level_has_held(d):
    start = local(5, 8)
    got = feed(d, flat(start, 0.5, 2253.0))
    assert got["derived/chargermain/outlander/charging"] == 0
    got = feed(d, flat(start + 30, 1, 2253.0))
    assert got["derived/chargermain/outlander/charging"] == 1 and got["derived/car/outlander/charging"] == 1
    assert got["derived/chargermain/leaf/charging"] == 0
    assert got["derived/chargermain/unknown/today"] == 0, "what came before is the Outlander's too"
    got = feed(d, idle(start + 100, 1))
    assert got["derived/car/outlander/charging"] == 0


def test_a_swap_within_seconds_divides_the_session(d):
    """26 Dec 2026: the Leaf unplugged and the Outlander on, 15 s between them."""
    start = local(26, 13, 5)
    feed(d, idle(local(26), 60))
    swap = start + 21 * 60
    got = feed(d, flat(start, 21, 2387.0, 2) + [(swap, 742.0), (swap + 2, 404.0), (swap + 10, 108.0),
               (swap + 16, 1077.0), (swap + 18, 1914.0)] + outlander(swap + 20, 68, 2))
    assert got["derived/chargermain/leaf/today"] == pytest.approx(2387 * 21 / 60, rel=0.01)
    assert got["derived/chargermain/outlander/today"] == pytest.approx(2253 * 68 / 60 + 500, rel=0.06)
    rolled = {r.key: r.value for r in d.tick(local(27, 0, 0, 5))}
    y = rolled["derived/chargermain/runs/yesterday"]
    assert [(s["car"], s["from"]) for s in y["sessions"]] == [("leaf", "13:05"), ("outlander", "13:26")]
    assert y["sessions"][0]["to"] == "13:26"
    assert y["date"] == "2026-12-26" and y["complete"] is True
    assert sum(c["wh"] for c in y["cars"].values()) == pytest.approx(y["wh"], abs=0.2)


def test_a_session_across_midnight_is_divided_there(d):
    feed(d, idle(local(28), 60))
    got = feed(d, leaf(local(28, 22, 30), 300))
    assert got["derived/chargermain/leaf/today"] == pytest.approx(2415 * 3.5, rel=0.01)
    y = d.entries["derived/chargermain/runs/yesterday"].operator.value
    assert y["cars"]["leaf"]["wh"] == pytest.approx(2415 * 1.5, rel=0.01)
    assert y["cars"]["leaf"]["cost"] == pytest.approx(0.95, abs=0.01)
    assert [(s["from"], s["to"]) for s in y["sessions"]] == [("22:30", "00:00")]


def test_a_car_identified_after_midnight_names_yesterdays_part_too(d):
    feed(d, idle(local(28), 60))
    got = feed(d, flat(local(28, 23, 59, 20), 3, 2253.0))
    y = got["derived/chargermain/runs/yesterday"]
    assert set(y["cars"]) == {"outlander"}


def test_a_charge_that_starts_in_the_taper_is_the_outlander(d):
    got = feed(d, flat(local(5, 8), 20, 900.0))
    assert got["derived/chargermain/outlander/today"] == pytest.approx(300, rel=0.02)


def test_a_short_low_load_is_unknown_and_not_listed(d):
    feed(d, idle(local(5), 60))
    got = feed(d, flat(local(5, 8), 1, 500.0) + idle(local(5, 8, 2), 20))
    assert got["derived/car/unknown/today"] > 0 and got["derived/car/outlander/today"] == 0
    y = {r.key: r.value for r in d.tick(local(6, 0, 0, 5))}["derived/chargermain/runs/yesterday"]
    assert y["sessions"] == [] and set(y["cars"]) == {"unknown"}


def test_yesterday_is_published_when_it_changes_not_at_every_reading(d):
    feed(d, idle(local(5), 60))
    assert "derived/chargermain/runs/yesterday" in feed(d, [(local(6, 0, 0, 2), 2.0)])
    assert "derived/chargermain/runs/yesterday" not in feed(d, [(local(6, 0, 0, 4), 2.0)])


def test_the_replay_reaches_back_to_yesterday(d):
    assert d.replay_since(MAIN, local(6, 9)) == local(5)


def test_a_car_on_the_office_charger_is_not_export(d):
    t = local(5, 10)
    for name, w in (("Inverter Two / pvInputPower", 3000.0), ("BMS - Leaf Bank / power", -100.0)):
        d.on_value(name, w, t)
    assert d.latest["derived/export/now"] == 2900
    d.on_value(OFFICE, 2400.0, t + 1)
    assert d.latest["derived/export/now"] == 500


def test_bad_options_are_refused():
    cars = [{"id": "leaf", "min_w": 2330}]
    for bad in ({"output": "sometimes"}, {"output": "wh"}, {"output": "wh", "car": "tesla"}):
        with pytest.raises(ValueError):
            emon_feed.CarCharge(cars=cars, **bad)
    with pytest.raises(ValueError):
        emon_feed.CarCharge("yesterday", [])
