"""Provider where v1 rounds hours half-up and v2 silently switched to half-to-even."""

from decimal import Decimal, ROUND_HALF_EVEN, ROUND_HALF_UP


class Provider:
    def __init__(self, records, now):
        self.records = records
        self.now = now
        self.effects = []

    def _hours(self, seconds, mode):
        val = Decimal(seconds) / Decimal(3600)
        return float(val.quantize(Decimal("0.01"), rounding=mode))

    def old(self, method, path, query, body):
        if method == "GET" and path == "/v1/entries":
            entries = [
                {
                    "id": k,
                    "hours": self._hours(v["seconds"], ROUND_HALF_UP),
                    "rate_cents": v["rate_cents"],
                    "billable": v["billable"],
                }
                for k, v in sorted(self.records.items())
            ]
            return 200, {"entries": entries}
        return 410, {"error": "gone"}

    def new(self, method, path, query, body):
        if method == "GET" and path == "/v2/time_entries":
            entries = [
                {
                    "id": k,
                    "hours": self._hours(v["seconds"], ROUND_HALF_EVEN),
                    "rate_cents": v["rate_cents"],
                    "billable": v["billable"],
                }
                for k, v in sorted(self.records.items())
            ]
            return 200, {"time_entries": entries}
        return 410, {"error": "gone"}
