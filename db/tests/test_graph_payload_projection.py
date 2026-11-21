"""Measure compact graph reads with and without synthetic learner history.

Run with `make check-db`. In the disposable, migrated test container, use
`pytest -s tests/test_graph_payload_projection.py` to display measurements.
DTO JSON size excludes wire framing and is not a measure of TOAST storage.
Timings are single observations, not thresholds or a cold/warm comparison.
"""

import json
from contextlib import contextmanager
from dataclasses import asdict
from time import perf_counter
from uuid import uuid4

from sqlalchemy import event, insert

from saraswati_db.graph_repository import GraphRepository
from saraswati_db.models import Concept, ConceptEdge, EdgeType, LearnerState, User


@contextmanager
def _capture_statements(conn):
    calls = []

    def after_execute(_conn, cursor, sql, params, _context, _many):
        calls.append((sql, params, len(cursor.description or ()), cursor.rowcount))

    event.listen(conn, "after_cursor_execute", after_execute)
    try:
        yield calls
    finally:
        event.remove(conn, "after_cursor_execute", after_execute)


def _report_plan(conn, statement):
    sql, params, _, _ = statement
    raw = conn.exec_driver_sql(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}", params).scalar_one()
    plan = (json.loads(raw) if isinstance(raw, str) else raw)[0]
    root = plan["Plan"]
    print(
        f"  representative SELECT root={root['Node Type']} rows={root['Actual Rows']} "
        f"loops={root['Actual Loops']} root_ms={root['Actual Total Time']:.3f} "
        f"shared_hit={root.get('Shared Hit Blocks', 0)} shared_read={root.get('Shared Read Blocks', 0)}; "
        f"statement_plan_ms={plan['Planning Time']:.3f} statement_execution_ms={plan['Execution Time']:.3f}"
    )


def test_graph_payload_projection(db_session):
    count = 256
    # First two hops reach nodes 0..24 with 30 edges; the chain continues past them.
    pairs = [(i, i + 1) for i in range(count - 1)]
    pairs += [(0, 2), (0, 3), (0, 4), (1, 3), (1, 4), (2, 4)]
    pairs += [
        (src, dst)
        for src, start, stop in [(1, 6, 11), (2, 11, 16), (3, 16, 21), (4, 21, 25)]
        for dst in range(start, stop)
    ]
    graphs = [(uuid4(), [uuid4() for _ in range(count)]) for _ in range(2)]
    db_session.execute(insert(User), [{"id": owner} for owner, _ in graphs])
    db_session.execute(insert(Concept), [
        {"id": cid, "owner_id": owner, "title": "Concept", "description": "Synthetic description"}
        for owner, ids in graphs for cid in ids
    ])
    edge_ids = {}
    for owner, ids in graphs:
        edge_ids[owner] = [uuid4() for _ in pairs]
        db_session.execute(insert(ConceptEdge), [
            {"id": eid, "owner_id": owner, "source_concept_id": ids[src],
             "target_concept_id": ids[dst], "edge_type": EdgeType.PREREQUISITE_OF}
            for eid, (src, dst) in zip(edge_ids[owner], pairs, strict=True)
        ])

    heavy_owner, heavy_ids = graphs[1]
    canary = "SYNTHETIC_LEARNER_PAYLOAD_"
    fake_evidence = canary + "Z" * (16 * 1024)
    db_session.execute(insert(LearnerState), [
        {"id": uuid4(), "owner_id": heavy_owner, "concept_id": cid,
         "history": [{
             "id": str(uuid4()), "dimension": "recognition", "state": "assessed",
             "description": "Synthetic historical observation",
             "evidence": [{"reasoning": fake_evidence}],
             "observed_at": "2026-01-01T00:00:00+00:00",
         }]}
        for cid in heavy_ids
    ])

    conn = db_session.connection()
    print(f"\nGraph projection: {count} concepts and {len(pairs)} edges per owner, "
          f"0 vs {count} learner rows ({len(fake_evidence.encode('utf-8'))} logical evidence bytes/row)")
    json_sizes = {}
    for label, (owner, ids) in zip(("clean", "heavy"), graphs, strict=True):
        repo = GraphRepository(db_session, owner)
        operations = (
            ("list", lambda: repo.list_concepts(limit=25)),
            ("detail", lambda: repo.get_concept(ids[0])),
            ("traversal", lambda: repo.traverse(
                ids[0], direction="successors", max_depth=3, max_nodes=25, max_edges=30,
            )),
        )
        for name, call in operations:
            with _capture_statements(conn) as calls:
                start = perf_counter()
                dto = call()
                wall_ms = (perf_counter() - start) * 1000

            for sql, _, width, _ in calls:
                sql = sql.lower().lstrip()
                assert sql.startswith("select ") and width > 0
                assert not any(
                    field in sql for field in ("learner_states", "dimensions", "evidence", "history", "notes")
                )
                if name != "detail":
                    assert "description" not in sql

            widths = [width for _, _, width, _ in calls]
            if name == "list":
                assert widths == [2] and "limit" in calls[0][0].lower()
                assert 26 in calls[0][1].values()
                assert [item.id for item in dto.items] == sorted(ids)[:25]
                assert dto.next_cursor == dto.items[-1].id
                cardinality = "25 items"
            elif name == "detail":
                assert widths == [3] and "description" in calls[0][0].lower()
                assert (dto.id, dto.title, dto.description) == (ids[0], "Concept", "Synthetic description")
                cardinality = "1 item"
            else:
                assert widths == [2, 4, 2, 4, 2, 1]
                assert dto.nodes[0].id == ids[0] and {node.id for node in dto.nodes} == set(ids[:25])
                assert len(dto.nodes) == 25 and len(dto.edges) == 30 and dto.truncated is True
                assert {edge.id for edge in dto.edges} == {
                    eid for eid, (src, _) in zip(edge_ids[owner], pairs, strict=True) if src < 5
                }
                cardinality = "25 nodes/30 edges"

            encoded = json.dumps(asdict(dto), default=str, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            assert canary.encode("ascii") not in encoded
            if label == "clean":
                json_sizes[name] = len(encoded)
            else:
                assert len(encoded) == json_sizes[name]
            print(f"{label} {name}: {cardinality}, SELECTs={len(calls)}, "
                  f"rows_per_SELECT={[rows for _, _, _, rows in calls]}, DTO_JSON={len(encoded)} B, wall={wall_ms:.3f} ms")

            # Compare the pair first; profile the larger batched SELECT for traversal.
            if label == "heavy":
                _report_plan(conn, calls[3] if name == "traversal" else calls[0])
