"""Set-based passport projections shared by the UI and reporting export."""

from collections import defaultdict
from functools import cached_property

from . import domain


def group_rows(rows, column):
    groups = defaultdict(list)
    for row in rows:
        groups[row[column]].append(row)
    return groups


def supplier_claims(tx, lot_ids=None):
    filters = {} if lot_ids is None else {"subject": lot_ids}
    claims = tx.select("ConnectorMessages", message_type="supplier_claim", **filters,
                       columns=("subject", "result", "sender", "reason_code", "payload_sha256"))
    revoked = {r["party_id"] for r in tx.select("Parties", revoked=1, columns=("party_id",))}
    return claims, revoked


class PassportReads:
    """Reuse data only inside one read operation; no process cache or database reset state."""

    def __init__(self, tx, battery_ids=None, states=None):
        self.tx = tx
        self.filters = {} if battery_ids is None else {"battery_id": battery_ids}
        if states is not None:
            self.states = states

    @cached_property
    def states(self):
        return self.tx.select("PassportState", **self.filters)

    @cached_property
    def links(self):
        return group_rows(self.tx.select("PassportLinks", **self.filters,
                                        columns=("battery_id", "linked_id", "link_type")), "battery_id")

    @cached_property
    def publications(self):
        committed = {s["battery_id"]: s["committed_version"] for s in self.states if s["committed_version"]}
        filters = {"battery_id": set(committed), "version": set(committed.values())}
        versions = {r["battery_id"]: r for r in self.tx.select(
            "PassportVersions", **filters, columns=("battery_id", "version", "committed_utc", "snapshot_sha256"))
                    if committed[r["battery_id"]] == r["version"]}
        receipts = {r["battery_id"]: r for r in self.tx.select(
            "SnapshotReceipts", **filters, columns=("battery_id", "version"))
                    if committed[r["battery_id"]] == r["version"]}
        return {s["battery_id"]: (versions.get(s["battery_id"]), receipts.get(s["battery_id"]))
                for s in self.states}

    @cached_property
    def requests(self):
        return self.tx.select("SecondLifeRequests", **self.filters)

    def _linked(self, battery_id, link_type):
        return next((r["linked_id"] for r in self.links.get(battery_id, []) if r["link_type"] == link_type), None)

    def public_rows(self):
        return [domain.public_view(s, *self.publications[s["battery_id"]],
                                   [{"battery_id": r["linked_id"], "link_type": r["link_type"]}
                                    for r in self.links.get(s["battery_id"], [])]) for s in self.states]

    def listing(self):
        return self.public_rows(), self.board()

    def board(self):
        successors = {b for b, links in self.links.items() if any(r["link_type"] == "predecessor" for r in links)}
        produced = [s for s in self.states if s["battery_id"] not in successors]
        committed = sum(1 for s in produced if s["committed_version"])
        text = f"{committed} of {len(produced)} passports committed"
        if successors:
            text += f"; {len(successors)} successor passport{'s' if len(successors) > 1 else ''}"
        return {"committed": committed, "total": len(produced), "successors": len(successors), "text": text}

    def report(self, lot_claim_ids=()):
        """Report rows and optional lot claims, with each lot and claim fetched at most once."""
        tx, states = self.tx, self.states
        builds = {s["build_id"] for s in states}
        batteries = {s["battery_id"] for s in states}
        sources = batteries | {link["linked_id"] for rows in self.links.values() for link in rows
                               if link["link_type"] == "predecessor"}
        package_ids = {(r["build_id"], r["battery_id"]) for r in tx.select(
            "PackageBatteries", build_id=builds, battery_id=sources, columns=("build_id", "battery_id"))}
        composition = defaultdict(list)
        for r in tx.select("PackageComposition", build_id=builds, battery_id=sources,
                           columns=("build_id", "battery_id", "lot_id", "material", "mass_kg")):
            composition[r["build_id"], r["battery_id"]].append(r)
        state_lots = {s["battery_id"]: domain.split_ids(s["lot_ids"]) for s in states}
        lot_ids = set().union(*state_lots.values(), (r["lot_id"] for rows in composition.values() for r in rows))
        if lot_claim_ids is None:
            lot_filters = {}
        elif lot_claim_ids:
            # Lot claims use the newest delivery even when that delivery is not the selected build.
            lot_filters = {"lot_id": lot_ids | set(lot_claim_ids)}
        else:
            lot_filters = {"build_id": builds, "lot_id": lot_ids}
        lots = {(r["build_id"], r["lot_id"]): r for r in tx.select("PackageLots", **lot_filters)}
        claims, revoked = supplier_claims(tx, {lot for _, lot in lots})
        claims_by_lot = group_rows(claims, "subject")
        status = {key: domain.claim_status(row, claims_by_lot[key[1]], revoked) for key, row in lots.items()}
        values = {r["battery_id"]: r["illustrative_value_eur"] for r in self.requests if r["status"] == "approved"}
        series = {p["build_id"]: p["series_id"] for p in tx.select(
            "Packages", build_id=builds, columns=("build_id", "series_id"))}
        rows = []
        for state in states:
            build, battery = state["build_id"], state["battery_id"]
            source = battery if (build, battery) in package_ids else self._linked(battery, "predecessor")
            parts = composition[build, source]
            shares = domain.recycled_shares(parts, {r["lot_id"]: lots[build, r["lot_id"]] for r in parts
                                                   if (build, r["lot_id"]) in lots})
            state_rows = {lot: lots[build, lot] for lot in state_lots[battery] if (build, lot) in lots}
            verified = domain.footprint_verified(state, state_rows, {lot: status[build, lot] for lot in state_rows})
            rows.append(domain.report_row(state, *self.publications[battery], shares,
                                          self._linked(battery, "successor"), values.get(battery), verified,
                                          series.get(build)))
        return rows, latest_lot_claims(tx, lot_claim_ids, lots, status)


def latest_lot_claims(tx, lot_ids, lots=None, status=None):
    if lot_ids is not None and not lot_ids:
        return []
    filters = {} if lot_ids is None else {"lot_id": lot_ids}
    if lots is None:
        lots = {(r["build_id"], r["lot_id"]): r for r in tx.select("PackageLots", **filters)}
        claims, revoked = supplier_claims(tx, {lot for _, lot in lots})
        grouped = group_rows(claims, "subject")
        status = {key: domain.claim_status(row, grouped[key[1]], revoked) for key, row in lots.items()}
    packages = {p["build_id"]: p for p in tx.select(
        "Packages", columns=("build_id", "build_sequence", "series_id"), build_id={build for build, _ in lots})}
    sequence = {build: p["build_sequence"] for build, p in packages.items()}
    latest = {}
    for build, lot in lots:
        if lot_ids is not None and lot not in lot_ids:
            continue
        if lot not in latest or sequence[build] > sequence[latest[lot][0]]:
            latest[lot] = (build, lot)
    cases = {r["lot_id"]: r["status"] for r in tx.select(
        "ComplianceCases", lot_id=set(latest), columns=("lot_id", "status"))}
    return [domain.lot_claim_row(lots[key], status[key], cases.get(lot, "none"), packages[key[0]]["series_id"])
            for lot, key in sorted(latest.items())]
