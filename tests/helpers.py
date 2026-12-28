def row(ts, percent=None, *, status="ok", charging=None, source="test", profile=None, **kw):
    base = dict.fromkeys(("health_percent", "full_mwh", "design_mwh"))
    return {**base, "ts": ts, "percent": percent, "status": status, "charging": charging,
            "source": source, "usage_profile": profile, **kw}


def discharge(start, hours, top=100, bottom=20, step=10, profile="anc"):
    """Evenly falling level; `hours` is the time of a full 100-point discharge."""
    seconds = hours * 36 * step
    return [row(start + i * seconds, p, profile=profile)
            for i, p in enumerate(range(top, bottom - 1, -step))]
