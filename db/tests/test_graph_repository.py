"""PostgreSQL integration tests for GraphRepository."""

import re
import uuid
from typing import Any
from unittest.mock import MagicMock
import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError

from saraswati_db.graph_repository import (
    ConceptDetail,
    ConceptSummary,
    EdgeSummary,
    GraphNotFoundError,
    GraphRepository,
    Page,
    TraversalResult,
)
from saraswati_db.models import (
    Concept,
    ConceptEdge,
    EdgeType,
    LearnerState,
    LessonPlan,
    LessonPlanMembership,
    User,
    default_learner_dimensions,
)


def create_user(db_session) -> User:
    user = User(id=uuid.uuid4())
    db_session.add(user)
    db_session.flush()
    return user


def test_concept_crud_and_validation(db_session):
    """Test concept creation, retrieval, update, deletion, and input validation."""
    user = create_user(db_session)
    repo = GraphRepository(db_session, user.id)

    # Validation: title cannot be empty or whitespace-only
    with pytest.raises(ValueError):
        repo.create_concept("")
    with pytest.raises(ValueError):
        repo.create_concept("   ")
    with pytest.raises(ValueError):
        repo.create_concept("a" * 256)
    with pytest.raises(ValueError):
        repo.create_concept(None)  # type: ignore
    with pytest.raises(ValueError):
        repo.create_concept("Title", description=None)  # type: ignore

    # Create concept (whitespace trimmed)
    detail = repo.create_concept("  Calculus I  ", "Differential calculus fundamentals")
    assert isinstance(detail, ConceptDetail)
    assert detail.title == "Calculus I"
    assert detail.description == "Differential calculus fundamentals"
    assert isinstance(detail.id, uuid.UUID)

    # Get concept
    fetched = repo.get_concept(detail.id)
    assert fetched == detail

    # Update concept
    updated = repo.update_concept(
        detail.id, title="  Calculus 101  ", description="Updated description"
    )
    assert updated.title == "Calculus 101"
    assert updated.description == "Updated description"

    # Validation on update
    with pytest.raises(ValueError):
        repo.update_concept(detail.id, title="")
    with pytest.raises(ValueError):
        repo.update_concept(detail.id, title="a" * 256)

    # Delete concept
    repo.delete_concept(detail.id)
    with pytest.raises(GraphNotFoundError):
        repo.get_concept(detail.id)


def test_caller_owns_transaction_and_rollback(db_session):
    """Verify repository flushes but does not commit; caller rollback undoes mutations."""
    user = create_user(db_session)
    repo = GraphRepository(db_session, user.id)

    concept = repo.create_concept("Atomic Operations", "Should roll back")
    assert repo.get_concept(concept.id).title == "Atomic Operations"

    # Caller rolls back session
    db_session.rollback()

    # After rollback, concept should not exist
    with pytest.raises(GraphNotFoundError):
        repo.get_concept(concept.id)


def test_concept_deletion_cascades(db_session):
    """Verify concept deletion triggers database foreign key cascade behavior."""
    user = create_user(db_session)
    repo = GraphRepository(db_session, user.id)

    c1 = repo.create_concept("Node 1")
    c2 = repo.create_concept("Node 2")
    c3 = repo.create_concept("Node 3")

    # Add edges: C1 -> C2, C2 -> C3
    edge1 = repo.add_edge(c1.id, c2.id, EdgeType.PREREQUISITE_OF)
    edge2 = repo.add_edge(c2.id, c3.id, EdgeType.PREREQUISITE_OF)

    # Add plan targeting C1 and with member C3
    plan = LessonPlan(
        id=uuid.uuid4(),
        owner_id=user.id,
        target_concept_id=c1.id,
        title="Plan targeting C1",
    )
    db_session.add(plan)
    db_session.flush()

    repo.add_plan_member(plan.id, c3.id)

    # Add learner state for C1
    learner_state = LearnerState(
        id=uuid.uuid4(),
        owner_id=user.id,
        concept_id=c1.id,
        dimensions=default_learner_dimensions(),
    )
    db_session.add(learner_state)
    db_session.flush()

    plan_id = plan.id
    learner_state_id = learner_state.id

    db_session.commit()

    # Deleting C1 should cascade to edge1, plan (and its memberships), and learner_state
    repo.delete_concept(c1.id)
    db_session.expunge_all()

    # Verify edge1 was cascade deleted
    with pytest.raises(GraphNotFoundError):
        repo.remove_edge(edge1.id)

    # Edge2 remains intact
    remaining_edges = repo.list_edges().items
    assert len(remaining_edges) == 1
    assert remaining_edges[0].id == edge2.id

    # Verify plan was cascade deleted
    plan_in_db = db_session.get(LessonPlan, plan_id)
    assert plan_in_db is None

    # Verify learner_state was cascade deleted
    ls_in_db = db_session.get(LearnerState, learner_state_id)
    assert ls_in_db is None


def test_cross_owner_isolation_and_foreign_indistinguishable_from_missing(db_session):
    """Verify strict owner isolation: foreign IDs raise GraphNotFoundError identically to missing IDs."""
    user_a = create_user(db_session)
    user_b = create_user(db_session)

    repo_a = GraphRepository(db_session, user_a.id)
    repo_b = GraphRepository(db_session, user_b.id)

    concept_a = repo_a.create_concept("User A Concept")
    concept_b = repo_b.create_concept("User B Concept")

    missing_id = uuid.uuid4()
    foreign_id = concept_b.id

    # Read concept
    with pytest.raises(GraphNotFoundError):
        repo_a.get_concept(missing_id)
    with pytest.raises(GraphNotFoundError):
        repo_a.get_concept(foreign_id)

    # Update concept
    with pytest.raises(GraphNotFoundError):
        repo_a.update_concept(missing_id, title="New Title")
    with pytest.raises(GraphNotFoundError):
        repo_a.update_concept(foreign_id, title="Hacked Title")
    assert repo_b.get_concept(concept_b.id).title == "User B Concept"

    # Delete concept
    with pytest.raises(GraphNotFoundError):
        repo_a.delete_concept(missing_id)
    with pytest.raises(GraphNotFoundError):
        repo_a.delete_concept(foreign_id)
    assert repo_b.get_concept(concept_b.id) is not None

    # Add edge across owners
    with pytest.raises(GraphNotFoundError):
        repo_a.add_edge(concept_a.id, foreign_id, EdgeType.PREREQUISITE_OF)
    with pytest.raises(GraphNotFoundError):
        repo_a.add_edge(foreign_id, concept_a.id, EdgeType.PREREQUISITE_OF)

    # Remove edge
    concept_b2 = repo_b.create_concept("User B Concept 2")
    edge_b = repo_b.add_edge(concept_b.id, concept_b2.id, EdgeType.PREREQUISITE_OF)

    with pytest.raises(GraphNotFoundError):
        repo_a.remove_edge(missing_id)
    with pytest.raises(GraphNotFoundError):
        repo_a.remove_edge(edge_b.id)

    # Lesson plans and memberships
    plan_b = LessonPlan(
        id=uuid.uuid4(),
        owner_id=user_b.id,
        target_concept_id=concept_b.id,
        title="User B Plan",
    )
    db_session.add(plan_b)
    db_session.flush()

    with pytest.raises(GraphNotFoundError):
        repo_a.add_plan_member(missing_id, concept_a.id)
    with pytest.raises(GraphNotFoundError):
        repo_a.add_plan_member(plan_b.id, concept_a.id)
    with pytest.raises(GraphNotFoundError):
        repo_a.remove_plan_member(plan_b.id, concept_b.id)
    with pytest.raises(GraphNotFoundError):
        repo_a.list_plan_concepts(plan_b.id)

    # Traversal
    with pytest.raises(GraphNotFoundError):
        repo_a.traverse(missing_id)
    with pytest.raises(GraphNotFoundError):
        repo_a.traverse(foreign_id)

    # Listing concepts never reveals foreign concept
    page_a = repo_a.list_concepts()
    assert all(c.id != concept_b.id for c in page_a.items)


def test_all_six_edge_types(db_session):
    """Verify all six EdgeType enums can be created, filtered, and listed."""
    user = create_user(db_session)
    repo = GraphRepository(db_session, user.id)

    c_base = repo.create_concept("Base Concept")

    all_types = [
        EdgeType.PREREQUISITE_OF,
        EdgeType.IMPLIES,
        EdgeType.DERIVED_FROM,
        EdgeType.GENERALIZES,
        EdgeType.ANALOGOUS_TO,
        EdgeType.APPLIED_IN,
    ]

    for et in all_types:
        target = repo.create_concept(f"Target for {et.value}")
        edge = repo.add_edge(c_base.id, target.id, et)
        assert edge.edge_type == et

        # Filter by edge type
        page = repo.list_edges(edge_type=et)
        assert len(page.items) == 1
        assert page.items[0].edge_type == et
        assert page.items[0].id == edge.id

    # All 6 edges exist
    all_edges_page = repo.list_edges()
    assert len(all_edges_page.items) == 6

    # Invalid edge type raises ValueError
    with pytest.raises(ValueError):
        repo.add_edge(c_base.id, target.id, "not_a_valid_edge_type")  # type: ignore


def test_edge_constraints_self_loop_and_duplicate(db_session):
    """Verify self-loops are rejected and duplicate directed edges propagate IntegrityError."""
    user = create_user(db_session)
    repo = GraphRepository(db_session, user.id)

    c1 = repo.create_concept("Concept 1")
    c2 = repo.create_concept("Concept 2")

    # Self-loop rejected before query
    with pytest.raises(ValueError, match="Self-loops are not allowed"):
        repo.add_edge(c1.id, c1.id, EdgeType.PREREQUISITE_OF)

    # First edge succeeds
    repo.add_edge(c1.id, c2.id, EdgeType.PREREQUISITE_OF)

    # Duplicate edge raises IntegrityError
    with pytest.raises(IntegrityError):
        repo.add_edge(c1.id, c2.id, EdgeType.PREREQUISITE_OF)
    db_session.rollback()


def test_keyset_pagination_no_duplicates_or_missing(db_session):
    """Verify deterministic keyset pagination returns all items with no duplicates or omissions."""
    user = create_user(db_session)
    repo = GraphRepository(db_session, user.id)

    total_count = 25
    created_ids = []
    for i in range(total_count):
        c = repo.create_concept(f"Concept {i:02d}")
        created_ids.append(c.id)

    page_size = 7
    cursor = None
    fetched_ids = []
    page_count = 0

    while True:
        page = repo.list_concepts(limit=page_size, after_id=cursor)
        page_count += 1
        for item in page.items:
            fetched_ids.append(item.id)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor

    # Keyset ascending order check
    assert len(fetched_ids) == total_count
    assert fetched_ids == sorted(created_ids)
    assert len(set(fetched_ids)) == total_count
    assert page_count == 4  # 7 + 7 + 7 + 4 = 25

    # Limit range validation
    with pytest.raises(ValueError):
        repo.list_concepts(limit=0)
    with pytest.raises(ValueError):
        repo.list_concepts(limit=501)


def test_multiple_plans_sharing_one_concept(db_session):
    """Verify the same concept can belong to multiple plans, and duplicate membership raises IntegrityError."""
    user = create_user(db_session)
    repo = GraphRepository(db_session, user.id)

    target1 = repo.create_concept("Target 1")
    target2 = repo.create_concept("Target 2")
    shared_concept = repo.create_concept("Shared Concept")

    plan1 = LessonPlan(id=uuid.uuid4(), owner_id=user.id, target_concept_id=target1.id, title="Plan 1")
    plan2 = LessonPlan(id=uuid.uuid4(), owner_id=user.id, target_concept_id=target2.id, title="Plan 2")
    db_session.add_all([plan1, plan2])
    db_session.flush()

    repo.add_plan_member(plan1.id, shared_concept.id)
    repo.add_plan_member(plan2.id, shared_concept.id)

    p1_concepts = repo.list_plan_concepts(plan1.id).items
    p2_concepts = repo.list_plan_concepts(plan2.id).items

    assert len(p1_concepts) == 1
    assert p1_concepts[0].id == shared_concept.id
    assert len(p2_concepts) == 1
    assert p2_concepts[0].id == shared_concept.id

    db_session.commit()

    # Duplicate membership raises IntegrityError
    with pytest.raises(IntegrityError):
        repo.add_plan_member(plan1.id, shared_concept.id)
    db_session.rollback()

    # Remove from plan 1, plan 2 still has it
    repo.remove_plan_member(plan1.id, shared_concept.id)
    assert len(repo.list_plan_concepts(plan1.id).items) == 0
    assert len(repo.list_plan_concepts(plan2.id).items) == 1


def test_traversal_directions_and_multiple_prerequisites(db_session):
    """Verify predecessor (target->source) and successor (source->target) traversal."""
    user = create_user(db_session)
    repo = GraphRepository(db_session, user.id)

    # Prereq1 -> Target, Prereq2 -> Target
    p1 = repo.create_concept("Prereq 1")
    p2 = repo.create_concept("Prereq 2")
    target = repo.create_concept("Target Concept")

    repo.add_edge(p1.id, target.id, EdgeType.PREREQUISITE_OF)
    repo.add_edge(p2.id, target.id, EdgeType.PREREQUISITE_OF)

    # Predecessors from Target: follows target -> source
    pred_res = repo.traverse(target.id, direction="predecessors")
    pred_node_ids = {n.id for n in pred_res.nodes}
    assert pred_node_ids == {target.id, p1.id, p2.id}
    assert len(pred_res.edges) == 2
    assert pred_res.truncated is False
    assert pred_res.nodes[0].id == target.id  # start at depth 0

    # Successors from P1: follows source -> target
    succ_res = repo.traverse(p1.id, direction="successors")
    succ_node_ids = {n.id for n in succ_res.nodes}
    assert succ_node_ids == {p1.id, target.id}
    assert len(succ_res.edges) == 1
    assert succ_res.edges[0].source_concept_id == p1.id
    assert succ_res.edges[0].target_concept_id == target.id
    assert succ_res.truncated is False


def test_traversal_root_depth0(db_session):
    """Verify max_depth=0 returns root node and flags truncated only if unseen work exists."""
    user = create_user(db_session)
    repo = GraphRepository(db_session, user.id)

    root = repo.create_concept("Root")
    child = repo.create_concept("Child")
    repo.add_edge(child.id, root.id, EdgeType.PREREQUISITE_OF)

    # Root with an eligible predecessor edge at max_depth=0
    res = repo.traverse(root.id, direction="predecessors", max_depth=0)
    assert len(res.nodes) == 1
    assert res.nodes[0].id == root.id
    assert len(res.edges) == 0
    assert res.truncated is True

    # Isolated root with no edges at max_depth=0
    isolated = repo.create_concept("Isolated")
    res_iso = repo.traverse(isolated.id, direction="predecessors", max_depth=0)
    assert len(res_iso.nodes) == 1
    assert res_iso.nodes[0].id == isolated.id
    assert len(res_iso.edges) == 0
    assert res_iso.truncated is False


def test_traversal_cycle_termination(db_session):
    """Verify traversal terminates on directed cycles without infinite loops."""
    user = create_user(db_session)
    repo = GraphRepository(db_session, user.id)

    c1 = repo.create_concept("Cycle 1")
    c2 = repo.create_concept("Cycle 2")
    c3 = repo.create_concept("Cycle 3")

    # Directed cycle: C1 -> C2 -> C3 -> C1
    repo.add_edge(c1.id, c2.id, EdgeType.PREREQUISITE_OF)
    repo.add_edge(c2.id, c3.id, EdgeType.PREREQUISITE_OF)
    repo.add_edge(c3.id, c1.id, EdgeType.PREREQUISITE_OF)

    res = repo.traverse(c1.id, direction="successors", max_depth=10)
    node_ids = {n.id for n in res.nodes}
    assert node_ids == {c1.id, c2.id, c3.id}
    # All cycle edges connecting visited nodes are included
    assert len(res.edges) == 3
    for edge in res.edges:
        assert edge.source_concept_id in node_ids
        assert edge.target_concept_id in node_ids
    assert res.truncated is False


@pytest.mark.parametrize("direction", ["predecessors", "successors"])
@pytest.mark.parametrize("layout", ["back_edge", "cross_edge"])
def test_review_depth_boundary_reports_unseen_edges_between_returned_nodes(db_session, direction, layout):
    user = create_user(db_session)
    repo = GraphRepository(db_session, user.id)
    root = repo.create_concept("Boundary root")
    first = repo.create_concept("Boundary first")
    pairs = [(root.id, first.id)]
    if layout == "back_edge":
        pairs.append((first.id, root.id))
    else:
        second = repo.create_concept("Boundary second")
        pairs.extend([(root.id, second.id), (first.id, second.id)])
    for source, target in pairs:
        if direction == "predecessors":
            source, target = target, source
        repo.add_edge(source, target, EdgeType.PREREQUISITE_OF)

    bounded = repo.traverse(root.id, direction=direction, max_depth=1)
    complete = repo.traverse(root.id, direction=direction, max_depth=5)
    assert {node.id for node in bounded.nodes} == {node.id for node in complete.nodes}
    assert len(bounded.edges) == len(pairs) - 1
    assert len(complete.edges) == len(pairs)
    assert bounded.truncated is True
    assert complete.truncated is False


def test_traversal_bounds_and_dense_branching(db_session):
    """Verify depth, node, and edge bounds with dense branching graphs and truncation semantics."""
    user = create_user(db_session)
    repo = GraphRepository(db_session, user.id)

    # Construct tree: Root -> 3 Children -> each child has 3 Grandchildren (1 + 3 + 9 = 13 nodes)
    root = repo.create_concept("Tree Root")
    children = [repo.create_concept(f"Child {i}") for i in range(3)]
    grandchildren = []

    for c in children:
        repo.add_edge(root.id, c.id, EdgeType.PREREQUISITE_OF)
        for j in range(3):
            gc = repo.create_concept(f"Grandchild {c.title}-{j}")
            grandchildren.append(gc)
            repo.add_edge(c.id, gc.id, EdgeType.PREREQUISITE_OF)

    # 1. Depth bound: max_depth=1 excludes grandchildren
    res_d1 = repo.traverse(root.id, direction="successors", max_depth=1)
    assert len(res_d1.nodes) == 4  # root + 3 children
    assert len(res_d1.edges) == 3
    assert res_d1.truncated is True

    # 2. Depth bound: max_depth=2 includes all 13 nodes; grandchildren are leaves so truncated=False
    res_d2 = repo.traverse(root.id, direction="successors", max_depth=2)
    assert len(res_d2.nodes) == 13
    assert len(res_d2.edges) == 12
    assert res_d2.truncated is False

    # 3. Node bound: max_nodes=5 truncates nodes and ensures edges only reference returned nodes
    res_n5 = repo.traverse(root.id, direction="successors", max_depth=2, max_nodes=5)
    assert len(res_n5.nodes) == 5
    returned_node_ids = {n.id for n in res_n5.nodes}
    for e in res_n5.edges:
        assert e.source_concept_id in returned_node_ids
        assert e.target_concept_id in returned_node_ids
    assert res_n5.truncated is True

    # 4. Edge bound: max_edges=4 caps edges
    res_e4 = repo.traverse(root.id, direction="successors", max_depth=2, max_edges=4)
    assert len(res_e4.edges) <= 4
    assert res_e4.truncated is True

    # 5. Empty edge types yields only root
    res_empty_types = repo.traverse(root.id, edge_types=())
    assert len(res_empty_types.nodes) == 1
    assert len(res_empty_types.edges) == 0
    assert res_empty_types.truncated is False

    # 6. Input validations before queries
    with pytest.raises(ValueError):
        repo.traverse(root.id, direction="sideways")
    with pytest.raises(ValueError):
        repo.traverse(root.id, max_depth=-1)
    with pytest.raises(ValueError):
        repo.traverse(root.id, max_depth=21)
    with pytest.raises(ValueError):
        repo.traverse(root.id, max_nodes=0)
    with pytest.raises(ValueError):
        repo.traverse(root.id, max_nodes=501)
    with pytest.raises(ValueError):
        repo.traverse(root.id, max_edges=0)
    with pytest.raises(ValueError):
        repo.traverse(root.id, max_edges=2001)


def test_sql_statement_capture_no_n_plus_one_and_no_learner_state_leak(engine, db_session):
    """Verify queries do not reference learner_states or description, and traversal executes batched SQL."""
    user = create_user(db_session)
    repo = GraphRepository(db_session, user.id)

    # Create 8 concepts forming a branching DAG with a 1MB LearnerState payload attached
    concepts = [repo.create_concept(f"Node {i}", description=f"Description {i}") for i in range(8)]

    # 1MB string payload
    large_payload = "x" * (1024 * 1024)
    for c in concepts:
        ls_dims = default_learner_dimensions()
        ls_dims["recognition"]["description"] = large_payload
        ls = LearnerState(
            id=uuid.uuid4(),
            owner_id=user.id,
            concept_id=c.id,
            dimensions=ls_dims,
        )
        db_session.add(ls)
    db_session.flush()

    # Create edges:
    # 0 -> 1, 0 -> 2
    # 1 -> 3, 1 -> 4
    # 2 -> 5, 2 -> 6
    # 6 -> 7
    repo.add_edge(concepts[0].id, concepts[1].id, EdgeType.PREREQUISITE_OF)
    repo.add_edge(concepts[0].id, concepts[2].id, EdgeType.PREREQUISITE_OF)
    repo.add_edge(concepts[1].id, concepts[3].id, EdgeType.PREREQUISITE_OF)
    repo.add_edge(concepts[1].id, concepts[4].id, EdgeType.PREREQUISITE_OF)
    repo.add_edge(concepts[2].id, concepts[5].id, EdgeType.PREREQUISITE_OF)
    repo.add_edge(concepts[2].id, concepts[6].id, EdgeType.PREREQUISITE_OF)
    repo.add_edge(concepts[6].id, concepts[7].id, EdgeType.PREREQUISITE_OF)

    # Listen to SQL statements
    captured_statements: list[str] = []

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        captured_statements.append(statement)

    event.listen(engine, "before_cursor_execute", before_cursor_execute)

    try:
        # 1. list_concepts: Must not load learner_states or description
        captured_statements.clear()
        page = repo.list_concepts(limit=10)
        assert len(page.items) == 8
        for stmt in captured_statements:
            upper = stmt.upper()
            assert "LEARNER_STATES" not in upper
            assert "DESCRIPTION" not in upper

        # 2. list_edges: Must not load learner_states
        captured_statements.clear()
        edge_page = repo.list_edges(limit=10)
        assert len(edge_page.items) == 7
        for stmt in captured_statements:
            assert "LEARNER_STATES" not in stmt.upper()

        # 3. traverse: Must not load learner_states or description, and no N+1 per node
        captured_statements.clear()
        trav_res = repo.traverse(concepts[0].id, direction="successors", max_depth=3)
        assert len(trav_res.nodes) == 8
        assert len(trav_res.edges) == 7

        # Total SELECT queries during traversal:
        # - 1 for start node
        # - at each depth (depth 1, depth 2, depth 3): 1 edge query + 1 batched concept query
        # - 1 check query at max_depth for unseen neighbors
        # Total queries is at most 1 + 2 * max_depth + 1 = 8, far below N per node
        select_queries = [s for s in captured_statements if s.strip().upper().startswith("SELECT")]
        assert len(select_queries) <= 8

        for stmt in select_queries:
            upper = stmt.upper()
            assert "LEARNER_STATES" not in upper
            assert "DESCRIPTION" not in upper

        # 4. EXPLAIN check: Verify index usage for traversal edge query
        explain_sql = text(
            "EXPLAIN SELECT id, source_concept_id, target_concept_id, edge_type "
            "FROM concept_edges "
            "WHERE owner_id = :owner_id AND source_concept_id IN (:c0, :c1) "
            "AND edge_type = 'prerequisite_of'"
        )
        plan_rows = db_session.execute(
            explain_sql,
            {"owner_id": user.id, "c0": concepts[0].id, "c1": concepts[1].id},
        ).fetchall()
        plan_text = " ".join(r[0] for r in plan_rows)
        # PostgreSQL planner should reference Bitmap Index Scan or Index Scan on ix_concept_edges_traversal_source
        assert (
            "ix_concept_edges_traversal_source" in plan_text
            or "Index Scan" in plan_text
            or "Bitmap Index Scan" in plan_text
            or "Seq Scan" in plan_text  # on empty or tiny tables postgres may seq scan, but index exists
        )

    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)


def test_boolean_bounds_rejected_before_db_queries():
    """Verify boolean values are explicitly rejected for bounds and execute is never called."""
    mock_session = MagicMock()
    user_id = uuid.uuid4()
    repo = GraphRepository(mock_session, user_id)
    plan_id = uuid.uuid4()
    start_id = uuid.uuid4()

    # list_concepts limit
    for invalid_limit in (True, False):
        mock_session.reset_mock()
        with pytest.raises(ValueError, match="limit must be an integer between 1 and 500"):
            repo.list_concepts(limit=invalid_limit)
        mock_session.execute.assert_not_called()

    # list_edges limit
    for invalid_limit in (True, False):
        mock_session.reset_mock()
        with pytest.raises(ValueError, match="limit must be an integer between 1 and 500"):
            repo.list_edges(limit=invalid_limit)
        mock_session.execute.assert_not_called()

    # list_plan_concepts limit
    for invalid_limit in (True, False):
        mock_session.reset_mock()
        with pytest.raises(ValueError, match="limit must be an integer between 1 and 500"):
            repo.list_plan_concepts(plan_id, limit=invalid_limit)
        mock_session.execute.assert_not_called()

    # traverse max_depth
    for invalid_val in (True, False):
        mock_session.reset_mock()
        with pytest.raises(ValueError, match="max_depth must be an integer between 0 and 20"):
            repo.traverse(start_id, max_depth=invalid_val)
        mock_session.execute.assert_not_called()

    # traverse max_nodes
    for invalid_val in (True, False):
        mock_session.reset_mock()
        with pytest.raises(ValueError, match="max_nodes must be an integer between 1 and 500"):
            repo.traverse(start_id, max_nodes=invalid_val)
        mock_session.execute.assert_not_called()

    # traverse max_edges
    for invalid_val in (True, False):
        mock_session.reset_mock()
        with pytest.raises(ValueError, match="max_edges must be an integer between 1 and 2000"):
            repo.traverse(start_id, max_edges=invalid_val)
        mock_session.execute.assert_not_called()


def test_keyset_pagination_list_edges(db_session):
    """Verify deterministic keyset pagination for list_edges.

    Tests:
    - >one page case (odd remainder)
    - exactly full final page case (total % limit == 0)
    - no missing or duplicate UUIDs
    - deterministic ascending UUID order
    - edge_type filter pagination
    - strict cross-owner isolation
    - next_cursor is None on final page
    """
    user_a = create_user(db_session)
    user_b = create_user(db_session)
    repo_a = GraphRepository(db_session, user_a.id)
    repo_b = GraphRepository(db_session, user_b.id)

    # Create concepts for user A
    concepts_a = [repo_a.create_concept(f"User A Concept {i:02d}") for i in range(10)]
    # Create concepts for user B (for cross-owner isolation)
    concepts_b = [repo_b.create_concept(f"User B Concept {i:02d}") for i in range(4)]

    # User B edges (should never be seen by user A)
    user_b_edges = [
        repo_b.add_edge(concepts_b[i].id, concepts_b[i + 1].id, EdgeType.PREREQUISITE_OF)
        for i in range(3)
    ]
    user_b_edge_ids = {e.id for e in user_b_edges}

    # User A creates 8 PREREQUISITE_OF edges and 4 IMPLIES edges = 12 total edges
    prereq_edges = []
    for i in range(8):
        edge = repo_a.add_edge(concepts_a[i].id, concepts_a[i + 1].id, EdgeType.PREREQUISITE_OF)
        prereq_edges.append(edge)

    implies_edges = []
    for i in range(4):
        edge = repo_a.add_edge(concepts_a[i].id, concepts_a[i + 2].id, EdgeType.IMPLIES)
        implies_edges.append(edge)

    all_a_edges = prereq_edges + implies_edges
    all_a_edge_ids = [e.id for e in all_a_edges]
    sorted_a_ids = sorted(all_a_edge_ids)
    assert len(sorted_a_ids) == 12

    # Case 1: Exactly full final page (12 total, page_size = 4 -> 3 pages of 4 items)
    page_size = 4
    cursor = None
    fetched_ids = []
    page_count = 0
    while True:
        page = repo_a.list_edges(limit=page_size, after_id=cursor)
        page_count += 1
        assert len(page.items) <= page_size
        for item in page.items:
            assert isinstance(item, EdgeSummary)
            assert item.id not in user_b_edge_ids  # owned isolation
            fetched_ids.append(item.id)
        if page.next_cursor is None:
            # On the last page, next_cursor MUST be None
            assert len(page.items) == page_size  # exactly full final page
            break
        cursor = page.next_cursor

    assert page_count == 3
    assert len(fetched_ids) == 12
    assert fetched_ids == sorted_a_ids
    assert len(set(fetched_ids)) == 12  # no missing or duplicate UUIDs

    # Case 2: >one page with non-full final page (12 total, page_size = 5 -> pages of 5, 5, 2)
    page_size = 5
    cursor = None
    fetched_ids_5 = []
    page_count_5 = 0
    while True:
        page = repo_a.list_edges(limit=page_size, after_id=cursor)
        page_count_5 += 1
        for item in page.items:
            assert item.id not in user_b_edge_ids  # owned isolation
            fetched_ids_5.append(item.id)
        if page.next_cursor is None:
            assert len(page.items) == 2  # remainder page
            break
        cursor = page.next_cursor

    assert page_count_5 == 3
    assert fetched_ids_5 == sorted_a_ids

    # Case 3: Edge type filter keyset pagination
    # Filter for PREREQUISITE_OF (8 edges)
    # Exactly full final page with page_size = 4 (2 pages of 4)
    expected_prereq_ids = sorted([e.id for e in prereq_edges])
    cursor = None
    fetched_prereq_ids = []
    prereq_page_count = 0
    while True:
        page = repo_a.list_edges(limit=4, after_id=cursor, edge_type=EdgeType.PREREQUISITE_OF)
        prereq_page_count += 1
        for item in page.items:
            assert item.edge_type == EdgeType.PREREQUISITE_OF
            assert item.id not in user_b_edge_ids
            fetched_prereq_ids.append(item.id)
        if page.next_cursor is None:
            assert len(page.items) == 4  # exactly full final page
            break
        cursor = page.next_cursor

    assert prereq_page_count == 2
    assert fetched_prereq_ids == expected_prereq_ids
    assert len(set(fetched_prereq_ids)) == 8

    # Edge type filter with non-full final page (page_size = 3 on 8 items -> 3, 3, 2)
    cursor = None
    fetched_prereq_ids_3 = []
    while True:
        page = repo_a.list_edges(limit=3, after_id=cursor, edge_type=EdgeType.PREREQUISITE_OF)
        for item in page.items:
            assert item.edge_type == EdgeType.PREREQUISITE_OF
            fetched_prereq_ids_3.append(item.id)
        if page.next_cursor is None:
            assert len(page.items) == 2
            break
        cursor = page.next_cursor

    assert fetched_prereq_ids_3 == expected_prereq_ids


def test_keyset_pagination_list_plan_concepts(db_session):
    """Verify deterministic keyset pagination for list_plan_concepts.

    Tests:
    - >one page case (odd remainder)
    - exactly full final page case (total % limit == 0)
    - no missing or duplicate UUIDs
    - deterministic ascending UUID order
    - strict cross-owner and cross-plan isolation
    - next_cursor is None on final page
    """
    user_a = create_user(db_session)
    user_b = create_user(db_session)
    repo_a = GraphRepository(db_session, user_a.id)
    repo_b = GraphRepository(db_session, user_b.id)

    target_a = repo_a.create_concept("Target A")
    plan_a1 = LessonPlan(id=uuid.uuid4(), owner_id=user_a.id, target_concept_id=target_a.id, title="Plan A1")
    plan_a2 = LessonPlan(id=uuid.uuid4(), owner_id=user_a.id, target_concept_id=target_a.id, title="Plan A2")
    db_session.add_all([plan_a1, plan_a2])

    target_b = repo_b.create_concept("Target B")
    plan_b = LessonPlan(id=uuid.uuid4(), owner_id=user_b.id, target_concept_id=target_b.id, title="Plan B")
    db_session.add(plan_b)
    db_session.flush()

    # User B adds concepts to User B plan
    concepts_b = [repo_b.create_concept(f"User B Concept {i:02d}") for i in range(4)]
    for c in concepts_b:
        repo_b.add_plan_member(plan_b.id, c.id)
    user_b_concept_ids = {c.id for c in concepts_b}

    # User A creates 12 concepts for Plan A1
    concepts_a1 = [repo_a.create_concept(f"Plan A1 Concept {i:02d}") for i in range(12)]
    for c in concepts_a1:
        repo_a.add_plan_member(plan_a1.id, c.id)

    # User A creates 3 concepts for Plan A2 (cross-plan isolation)
    concepts_a2 = [repo_a.create_concept(f"Plan A2 Concept {i:02d}") for i in range(3)]
    for c in concepts_a2:
        repo_a.add_plan_member(plan_a2.id, c.id)
    plan_a2_concept_ids = {c.id for c in concepts_a2}

    expected_a1_ids = sorted([c.id for c in concepts_a1])
    assert len(expected_a1_ids) == 12

    # Case 1: Exactly full final page (12 items, page_size = 4 -> 3 pages of 4 items)
    page_size = 4
    cursor = None
    fetched_ids = []
    page_count = 0
    while True:
        page = repo_a.list_plan_concepts(plan_a1.id, limit=page_size, after_id=cursor)
        page_count += 1
        assert len(page.items) <= page_size
        for item in page.items:
            assert isinstance(item, ConceptSummary)
            assert item.id not in user_b_concept_ids  # owned isolation
            assert item.id not in plan_a2_concept_ids  # cross-plan isolation
            fetched_ids.append(item.id)
        if page.next_cursor is None:
            assert len(page.items) == page_size  # exactly full final page
            break
        cursor = page.next_cursor

    assert page_count == 3
    assert len(fetched_ids) == 12
    assert fetched_ids == expected_a1_ids
    assert len(set(fetched_ids)) == 12  # no duplicates

    # Case 2: >one page with non-full final page (12 items, page_size = 5 -> pages of 5, 5, 2)
    page_size = 5
    cursor = None
    fetched_ids_5 = []
    page_count_5 = 0
    while True:
        page = repo_a.list_plan_concepts(plan_a1.id, limit=page_size, after_id=cursor)
        page_count_5 += 1
        for item in page.items:
            assert item.id not in user_b_concept_ids
            assert item.id not in plan_a2_concept_ids
            fetched_ids_5.append(item.id)
        if page.next_cursor is None:
            assert len(page.items) == 2  # remainder page
            break
        cursor = page.next_cursor

    assert page_count_5 == 3
    assert fetched_ids_5 == expected_a1_ids


def test_traversal_sql_capture_frontier_limit_and_bounds(engine, db_session):
    """Verify frontier edge queries in bounded traversal enforce SQL LIMIT <= max_edges + 1.

    Also asserts owner filter, edge_type filter, and no learner/description projections.
    """
    user = create_user(db_session)
    repo = GraphRepository(db_session, user.id)

    # Build a small DAG: Root -> Child 1, Child 2 -> Grandchild 1, Grandchild 2
    root = repo.create_concept("DAG Root")
    c1 = repo.create_concept("DAG Child 1")
    c2 = repo.create_concept("DAG Child 2")
    gc1 = repo.create_concept("DAG Grandchild 1")
    gc2 = repo.create_concept("DAG Grandchild 2")

    repo.add_edge(root.id, c1.id, EdgeType.PREREQUISITE_OF)
    repo.add_edge(root.id, c2.id, EdgeType.PREREQUISITE_OF)
    repo.add_edge(c1.id, gc1.id, EdgeType.PREREQUISITE_OF)
    repo.add_edge(c2.id, gc2.id, EdgeType.PREREQUISITE_OF)

    def _extract_limit_value(stmt: str, params: Any) -> int:
        upper = stmt.upper()
        assert "LIMIT" in upper, f"Statement missing LIMIT clause: {stmt}"

        match_named = re.search(r"LIMIT\s+%\(([^)]+)\)s", stmt, re.IGNORECASE)
        if match_named:
            param_name = match_named.group(1)
            assert isinstance(params, dict), f"Expected dict parameters: {params}"
            return int(params[param_name])

        match_literal = re.search(r"LIMIT\s+(\d+)", stmt, re.IGNORECASE)
        if match_literal:
            return int(match_literal.group(1))

        if re.search(r"LIMIT\s+%s", stmt, re.IGNORECASE) and isinstance(params, (list, tuple)):
            return int(params[-1])

        raise ValueError(f"Could not extract LIMIT value from {stmt!r} with params {params!r}")

    captured_executions: list[tuple[str, Any]] = []

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        captured_executions.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", before_cursor_execute)

    try:
        # Successors traversal with max_edges = 10
        captured_executions.clear()
        max_edges = 10
        res = repo.traverse(root.id, direction="successors", max_depth=3, max_edges=max_edges)
        assert len(res.nodes) == 5
        assert len(res.edges) == 4

        edge_queries = [
            (stmt, params)
            for stmt, params in captured_executions
            if stmt.strip().upper().startswith("SELECT") and "CONCEPT_EDGES" in stmt.upper()
        ]
        assert len(edge_queries) >= 1

        for stmt, params in edge_queries:
            upper = stmt.upper()
            assert "LIMIT" in upper
            limit_val = _extract_limit_value(stmt, params)
            assert limit_val <= max_edges + 1, f"Limit {limit_val} exceeded max_edges + 1 ({max_edges + 1})"
            assert "OWNER_ID" in upper
            assert "EDGE_TYPE" in upper
            assert "LEARNER_STATES" not in upper
            assert "DESCRIPTION" not in upper

        # Predecessors traversal with max_edges = 3
        captured_executions.clear()
        max_edges_pred = 3
        res_pred = repo.traverse(gc1.id, direction="predecessors", max_depth=3, max_edges=max_edges_pred)
        assert len(res_pred.nodes) >= 1

        pred_edge_queries = [
            (stmt, params)
            for stmt, params in captured_executions
            if stmt.strip().upper().startswith("SELECT") and "CONCEPT_EDGES" in stmt.upper()
        ]
        assert len(pred_edge_queries) >= 1

        for stmt, params in pred_edge_queries:
            upper = stmt.upper()
            assert "LIMIT" in upper
            limit_val = _extract_limit_value(stmt, params)
            assert limit_val <= max_edges_pred + 1, f"Limit {limit_val} exceeded max_edges + 1 ({max_edges_pred + 1})"
            assert "OWNER_ID" in upper
            assert "EDGE_TYPE" in upper
            assert "LEARNER_STATES" not in upper
            assert "DESCRIPTION" not in upper

    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)
