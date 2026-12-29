"""Old integration calling GET /v1/entries."""

import math


def run(req, http):
    resp = http.request("GET", "/v1/entries", {"project": req["project"]})
    if resp.status != 200:
        raise RuntimeError(f"api error {resp.status}")
    total_cents = 0
    for entry in resp.body["entries"]:
        if not entry["billable"]:
            continue
        # Bill started tenths of an hour
        tenths = math.ceil(entry["hours"] * 10 - 1e-9)
        total_cents += int(tenths * entry["rate_cents"] / 10)
    return {"project": req["project"], "total_cents": total_cents}
