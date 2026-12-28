import csv
import json
import subprocess
import sys
from pathlib import Path

import pytest

from battwatch_ext.cli import Exit, main
from battwatch_ext.storage import Storage

FIXTURES = Path(__file__).parent / "fixtures"
MIXED = str(FIXTURES / "mixed.json")


@pytest.fixture
def cli(tmp_path, capsys):
    db = str(tmp_path / "history.db")

    def run(*args, as_json=True):
        code = main([*args, "--db", db, *(["--json"] if as_json else [])])
        out = capsys.readouterr().out
        return code, json.loads(out) if as_json else out
    run.db = db
    return run


def fixture(tmp_path, data):
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def pnp(battery, connected):
    return {"pnp": [{"instance_id": "BTHENUM\\DEV_020000000001\\1", "name": "Навушники",
                     "battery": battery, "connected": connected}]}


@pytest.mark.parametrize("data,expected", [
    ({"pnp": []}, Exit.NO_DEVICES),
    (pnp(None, False), Exit.NO_DATA),
    (pnp(100, False), Exit.NO_DATA),
    (pnp(None, True), Exit.NO_DATA),
    (pnp(80, True), Exit.OK),
    ({**pnp(80, True), "gatt": {"error": "adapter off"}}, Exit.SOURCE_FAILED),
    ({**pnp(80, True), "gatt": {"unavailable": "not installed"}}, Exit.OK),
])
def test_scan_exit_codes(cli, tmp_path, data, expected):
    code, out = cli("scan", "--mock", fixture(tmp_path, data))
    assert code == expected
    assert set(out) == {"devices", "issues", "alerts"}


def test_scan_check(cli, tmp_path):
    assert cli("scan", "--check", "--mock", fixture(tmp_path, pnp(5, True)))[0] == Exit.CRITICAL
    assert cli("scan", "--check", "--mock", fixture(tmp_path, pnp(5, False)))[0] == Exit.NO_DATA


def test_no_save_and_diagnose_leave_history_empty(cli):
    cli("scan", "--no-save", "--mock", MIXED)
    code, out = cli("diagnose", "--mock", MIXED)
    assert code == Exit.SOURCE_FAILED  # the fixture contains a GATT error
    assert [s["adapter"] for s in out["sources"]] == ["pnp", "gatt", "hid", "gamepad"]
    assert cli("devices")[0] == Exit.NO_DEVICES


def test_watch_prints_one_json_object_per_poll(cli, capsys):
    main(["watch", "--count", "1", "--json", "--mock", MIXED, "--db", cli.db])
    first = capsys.readouterr()
    main(["watch", "--count", "1", "--json", "--mock", MIXED, "--db", cli.db])
    second = capsys.readouterr()
    assert len(first.out.splitlines()) == 1
    assert "ALERT [critical] LE Mouse" in first.err
    assert json.loads(second.out)["alerts"] == [] and "ALERT" not in second.err


def test_watch_once_stores_and_alerts(cli, capsys):
    argv = ["watch", "--once", "--mock", MIXED, "--db", cli.db]
    assert main(argv) == Exit.SOURCE_FAILED  # the fixture contains a GATT error
    assert "ALERT [critical] LE Mouse" in capsys.readouterr().err
    assert cli("history", "LE Mouse")[1]["readings"][0]["percent"] == 9
    main(argv)
    assert "ALERT" not in capsys.readouterr().err


def test_power_bank_workflow(cli):
    assert cli("device", "add", "Demo Bank")[0] == Exit.OK
    assert cli("wear", "demo bank")[1]["devices"][0]["status"] == "unavailable"
    _, out = cli("profile", "set", "demo", "--rated-mah", "10000")
    assert out["profile"]["rated_wh"] == 37
    cli("cycle", "start", "demo")
    _, out = cli("cycle", "finish", "demo", "--mah", "5150", "--volts", "5", "--temperature", "22")
    assert out["cycles"][0]["energy_wh"] == 25.75
    assert out["equivalent_full_cycles"] == 1
    code, out = cli("wear", "demo")
    [device] = out["devices"]
    assert code == Exit.OK
    assert (device["status"], device["confidence"]) == ("wear_estimated", "low")
    assert device["wear_estimated"]["percent"] == 20
    assert device["wear_reported"] is None


def test_import_metered_cycles(cli, capsys):
    cli("device", "add", "Demo Bank")
    cli("profile", "set", "demo", "--rated-output-wh", "20")
    file = str(FIXTURES / "meter_cycles.csv")
    code, out = cli("cycle", "import", "demo", file)
    assert code == Exit.OK
    assert [(c["energy_wh"], c["energy_source"]) for c in out["cycles"]] == [
        (16.0, "usb_meter"), (16.25, "usb_meter"), (16.1, "manual")]
    assert len(cli("cycle", "import", "demo", file)[1]["cycles"]) == 3  # re-reading adds nothing
    [device] = cli("wear", "demo")[1]["devices"]
    assert device["wear_estimated"]["confidence"] == "medium"  # one record is not from a meter


def test_link_wired_and_wireless_modes_by_name(cli):
    mock = str(FIXTURES / "usb.json")
    cli("scan", "--mock", mock)
    assert cli("device", "alias", "Demo Headset BT", "Demo Headset USB")[0] == Exit.OK
    assert cli("device", "alias", "Demo Headset BT", "no such name")[0] == Exit.NOT_FOUND
    _, out = cli("scan", "--mock", mock)
    [headset] = [d for d in out["devices"] if "Headset" in d["device"]["name"]]
    assert (headset["status"], headset["percent"], headset["connection"]) == ("unsupported", None, "usb")
    text = cli("scan", "--mock", mock, as_json=False)[1]
    assert "TRANSPORT" in text and "charging" in text


def test_wear_of_percent_only_device(cli, tmp_path):
    cli("scan", "--mock", fixture(tmp_path, pnp(80, True)))
    code, out = cli("wear")
    assert code == Exit.NO_DATA
    assert (out["devices"][0]["status"], out["devices"][0]["confidence"]) == ("unavailable", "none")


def test_percent_reset_is_found_in_history(cli, tmp_path):
    from battwatch_ext.models import Device, Reading, Status
    device = Device("mac:02:00:00:00:00:01", "Buds")
    with Storage(cli.db) as store:
        store.record(Reading(device, ts, Status.OK, "t", percent=p) for ts, p in ((0, 40), (60, 5), (3600, 5), (3660, 100)))
    _, out = cli("anomalies", "buds")
    assert [a["kind"] for a in out["anomalies"]] == ["sudden_drop", "unexplained_rise"]


def test_export_files(cli, tmp_path):
    cli("scan", "--mock", fixture(tmp_path, pnp(80, True)))
    target = tmp_path / "out.csv"
    assert main(["export", "-o", str(target), "--db", cli.db]) == Exit.OK
    with open(target, encoding="utf-8-sig", newline="") as stream:
        [row] = csv.DictReader(stream)
    assert (row["name"], row["percent"]) == ("Навушники", "80")
    _, rows = cli("export", "--format", "json")
    assert rows[0]["percent"] == 80


def test_error_codes(cli):
    code, out = cli("wear", "missing")
    assert code == Exit.NOT_FOUND and "missing" in out["error"]
    cli("device", "add", "Bank")
    assert cli("cycle", "finish", "bank")[0] == Exit.ERROR
    assert cli("scan", "--mock", "no-such-file.json")[0] == Exit.ERROR


@pytest.mark.parametrize("argv", [
    [], ["scan", "--bogus"], ["watch", "--interval", "1"], ["watch", "--once", "--count", "2"], ["cycle", "finish", "x", "--mah", "100"]])
def test_usage_errors(argv):
    with pytest.raises(SystemExit) as error:
        main(argv)
    assert error.value.code == Exit.USAGE


def test_cli_works_without_gui_packages(tmp_path):
    code = ("import sys; sys.modules['pystray'] = sys.modules['PIL'] = None\n"
            "from battwatch_ext.cli import main\n"
            f"db = {str(tmp_path / 'h.db')!r}\n"
            f"assert main(['scan', '--mock', {MIXED!r}, '--db', db]) == 5\n"
            f"sys.exit(main(['tray', '--mock', {MIXED!r}, '--db', db]))")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == Exit.MISSING_PACKAGE, done.stderr
    assert "pystray" in done.stderr
