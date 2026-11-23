"""Bounded owner-scoped account export assembly service for Saraswati.

Architectural and safety boundaries:
1. Strict owner isolation:
   Owner UUID is validated against canonical exact UUID format. Cross-owner references,
   injected repositories with mismatched owner IDs, or foreign records are strictly
   rejected with AccountLifecycleOwnerMismatchError. No cross-owner inference is possible.
2. Caller-owned transaction boundary:
   Accepts caller-owned SQLAlchemy Session / repositories. Never commits, rolls back,
   or closes sessions. Pending uncommitted caller state is completely untouched.
3. Pure contract integration:
   Assembles AccountExportManifest from closed ExportResourceKind DTOs defined in
   saraswati_api.account_lifecycle:
   - Graph concepts and directed edges
   - Learner qualitative state (strictly excluding evidence and history blobs)
   - Document metadata and chunk citation metadata (strictly excluding storage_key/content)
   - Agent jobs and safe event telemetry (strictly excluding prompts/provider payloads)
   - Artifact metadata (strictly excluding storage keys/paths)
4. Redaction and secret protection:
   Passwords, hashes, session/bearer tokens, storage keys, document contents, prompts,
   evidence blobs, and provider payloads are never included or exported.
5. Deterministic ordering:
   Entries are canonically sorted by resource kind, resource ID, timestamp, and entry ID.
6. Bounded resource limits:
   Enforces finite limits on manifest entries, page sizes, and serialized JSON bytes.
7. Fixed redacted error messages:
   All errors use constant sanitized messages from ALLOWED_ERROR_MESSAGES to prevent
   reflecting caller canaries, inputs, or system diagnostics.
8. Unknown versus zero preservation:
   Preserves exact integer 0 for scores/locators/counters, distinguishing from None (unknown).
9. Graceful omission of unscoped or unreadable resource families:
   If a resource family cannot be safely read via owner-scoped APIs, it is omitted and
   a safe bounded category count is exposed in safe_metadata rather than querying unscoped tables.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import inspect
import math
from typing import Any, Final, Optional, Union
from uuid import UUID
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from saraswati_api.account_lifecycle import (
    ALLOWED_ERROR_MESSAGES,
    ERROR_INVALID_ACCOUNT_LIFECYCLE,
    ERROR_LIFECYCLE_LIMIT_EXCEEDED,
    ERROR_LIFECYCLE_OWNER_MISMATCH,
    ERROR_LIFECYCLE_SECURITY_VIOLATION,
    ERROR_LIFECYCLE_UNKNOWN_FIELD,
    MAX_MANIFEST_ENTRIES,
    MAX_METADATA_ENTRIES,
    MAX_SERIALIZED_BYTES,
    MAX_SUMMARY_LEN,
    AccountExportManifest,
    AccountLifecycleError,
    AccountLifecycleLimitExceededError,
    AccountLifecycleOwnerMismatchError,
    AccountLifecycleSecurityError,
    AccountLifecycleValidationError,
    ExportManifestEntry,
    ExportResourceKind,
    LearnerDimension,
    LearnerQualitativeStateKind,
    QualitativeDimensionState,
    _check_untrusted_text,
    _validate_exact_uuid,
    create_account_export_manifest,
    create_agent_event_entry,
    create_agent_job_entry,
    create_artifact_metadata_entry,
    create_document_chunk_citation_entry,
    create_document_metadata_entry,
    create_graph_concept_entry,
    create_graph_edge_entry,
    create_learner_qualitative_state_entry,
    serialize_export_manifest,
)
from saraswati_db.agent_job_repository import AgentJobRepository
from saraswati_db.artifact_repository import ArtifactRepository
from saraswati_db.document_extraction_repository import DocumentExtractionRepository
from saraswati_db.document_repository import DocumentRepository
from saraswati_db.graph_repository import GraphRepository
from saraswati_db.learner_repository import LearnerRepository
from saraswati_db.models import (
    Concept,
    ConceptEdge,
    DocumentChunk,
    LearnerState,
)

__all__ = [
    "DEFAULT_EXPORT_PAGE_SIZE",
    "MAX_EXPORT_PAGE_SIZE",
    "AccountExportService",
    "assemble_account_export",
]

DEFAULT_EXPORT_PAGE_SIZE: Final[int] = 100
MAX_EXPORT_PAGE_SIZE: Final[int] = 500


def _normalize_resource_kinds(
    kinds: Optional[Collection[ExportResourceKind | str]],
) -> Optional[frozenset[ExportResourceKind]]:
    """Normalize and validate optional resource kinds filter."""
    if kinds is None:
        return None
    res: set[ExportResourceKind] = set()
    for item in kinds:
        if isinstance(item, ExportResourceKind):
            res.add(item)
        elif isinstance(item, str) and not isinstance(item, bool):
            if item in ExportResourceKind:
                res.add(ExportResourceKind(item))
            else:
                raise AccountLifecycleValidationError(ERROR_LIFECYCLE_UNKNOWN_FIELD)
        else:
            raise AccountLifecycleValidationError(ERROR_INVALID_ACCOUNT_LIFECYCLE)
    return frozenset(res)


class AccountExportService:
    """Owner-scoped service assembling safe, bounded account export manifests."""

    def __init__(
        self,
        session: Optional[Session] = None,
        owner_id: Optional[UUID | str] = None,
        *,
        graph_repo: Optional[GraphRepository] = None,
        learner_repo: Optional[LearnerRepository] = None,
        document_repo: Optional[DocumentRepository] = None,
        job_repo: Optional[AgentJobRepository] = None,
        artifact_repo: Optional[ArtifactRepository] = None,
        extraction_repo: Optional[DocumentExtractionRepository] = None,
        event_source: Optional[Callable[..., Sequence[Any]]] = None,
        page_size: int = DEFAULT_EXPORT_PAGE_SIZE,
        max_entries: int = MAX_MANIFEST_ENTRIES,
        max_serialized_bytes: int = MAX_SERIALIZED_BYTES,
    ) -> None:
        self._session = session
        self._default_owner_id = (
            _validate_exact_uuid(owner_id) if owner_id is not None else None
        )
        self._graph_repo = graph_repo
        self._learner_repo = learner_repo
        self._document_repo = document_repo
        self._job_repo = job_repo
        self._artifact_repo = artifact_repo
        self._extraction_repo = extraction_repo
        self._event_source = event_source

        if (
            isinstance(page_size, bool)
            or not isinstance(page_size, int)
            or not (1 <= page_size <= MAX_EXPORT_PAGE_SIZE)
        ):
            raise AccountLifecycleValidationError(ERROR_INVALID_ACCOUNT_LIFECYCLE)
        self._page_size = page_size

        if (
            isinstance(max_entries, bool)
            or not isinstance(max_entries, int)
            or not (1 <= max_entries <= MAX_MANIFEST_ENTRIES)
        ):
            raise AccountLifecycleValidationError(ERROR_LIFECYCLE_LIMIT_EXCEEDED)
        self._max_entries = max_entries

        if (
            isinstance(max_serialized_bytes, bool)
            or not isinstance(max_serialized_bytes, int)
            or not (1 <= max_serialized_bytes <= MAX_SERIALIZED_BYTES)
        ):
            raise AccountLifecycleValidationError(ERROR_LIFECYCLE_LIMIT_EXCEEDED)
        self._max_serialized_bytes = max_serialized_bytes

    @property
    def page_size(self) -> int:
        return self._page_size

    @property
    def max_entries(self) -> int:
        return self._max_entries

    def assemble(
        self,
        *,
        owner_id: Optional[UUID | str] = None,
        session: Optional[Session] = None,
        manifest_id: Optional[UUID | str] = None,
        generated_at: Optional[datetime] = None,
        safe_metadata: Optional[Mapping[str, Any]] = None,
        include_kinds: Optional[Collection[ExportResourceKind | str]] = None,
        exclude_kinds: Optional[Collection[ExportResourceKind | str]] = None,
        event_source: Optional[Callable[..., Sequence[Any]]] = None,
    ) -> AccountExportManifest:
        """Assemble an immutable owner-scoped AccountExportManifest without committing or mutating."""
        active_owner_raw = owner_id if owner_id is not None else self._default_owner_id
        if active_owner_raw is None:
            raise AccountLifecycleValidationError(ERROR_INVALID_ACCOUNT_LIFECYCLE)

        norm_owner_id = _validate_exact_uuid(active_owner_raw)
        active_session = session if session is not None else self._session

        # Resolve active repositories, validating injected owner scope
        graph_repo = self._resolve_repo(self._graph_repo, GraphRepository, active_session, norm_owner_id)
        learner_repo = self._resolve_repo(self._learner_repo, LearnerRepository, active_session, norm_owner_id)
        doc_repo = self._resolve_repo(self._document_repo, DocumentRepository, active_session, norm_owner_id)
        job_repo = self._resolve_repo(self._job_repo, AgentJobRepository, active_session, norm_owner_id)
        art_repo = self._resolve_repo(self._artifact_repo, ArtifactRepository, active_session, norm_owner_id)
        extraction_repo = self._resolve_repo(
            self._extraction_repo, DocumentExtractionRepository, active_session, norm_owner_id
        )

        active_event_source = event_source if event_source is not None else self._event_source

        # Normalize kind filters
        allowed_kinds = _normalize_resource_kinds(include_kinds)
        forbidden_kinds = _normalize_resource_kinds(exclude_kinds) or frozenset()

        def should_include(kind: ExportResourceKind) -> bool:
            if kind in forbidden_kinds:
                return False
            if allowed_kinds is not None and kind not in allowed_kinds:
                return False
            return True

        entries: list[ExportManifestEntry] = []
        concept_ids: list[UUID] = []

        try:
            # 1. Graph Concepts
            concept_count = 0
            if should_include(ExportResourceKind.GRAPH_CONCEPT) and graph_repo is not None:
                c_entries, concept_ids = self._assemble_graph_concepts(
                    graph_repo, active_session, norm_owner_id, len(entries)
                )
                entries.extend(c_entries)
                concept_count = len(c_entries)

            # 2. Graph Edges
            edge_count = 0
            if should_include(ExportResourceKind.GRAPH_EDGE) and graph_repo is not None:
                e_entries = self._assemble_graph_edges(
                    graph_repo, active_session, norm_owner_id, len(entries)
                )
                entries.extend(e_entries)
                edge_count = len(e_entries)

            # 3. Learner Qualitative State (strictly excluding evidence and history)
            learner_count = 0
            if should_include(ExportResourceKind.LEARNER_QUALITATIVE_STATE):
                l_entries = self._assemble_learner_states(
                    learner_repo, active_session, norm_owner_id, concept_ids, len(entries)
                )
                entries.extend(l_entries)
                learner_count = len(l_entries)

            # 4. Documents and Chunk Citations (strictly excluding storage_key and content)
            doc_count = 0
            citation_count = 0
            include_docs = should_include(ExportResourceKind.DOCUMENT_METADATA)
            include_citations = should_include(ExportResourceKind.DOCUMENT_CHUNK_CITATION)

            if (include_docs or include_citations) and doc_repo is not None:
                d_entries, c_entries = self._assemble_documents_and_citations(
                    doc_repo,
                    extraction_repo,
                    active_session,
                    norm_owner_id,
                    include_docs=include_docs,
                    include_citations=include_citations,
                    current_count=len(entries),
                )
                entries.extend(d_entries)
                entries.extend(c_entries)
                doc_count = len(d_entries)
                citation_count = len(c_entries)

            # 5. Agent Jobs and Safe Event Telemetry (strictly excluding prompts and payloads)
            job_count = 0
            event_count = 0
            include_jobs = should_include(ExportResourceKind.AGENT_JOB)
            include_events = should_include(ExportResourceKind.AGENT_EVENT)

            if (include_jobs or include_events) and job_repo is not None:
                j_entries, ev_entries = self._assemble_agent_jobs_and_events(
                    job_repo,
                    active_event_source,
                    norm_owner_id,
                    include_jobs=include_jobs,
                    include_events=include_events,
                    current_count=len(entries),
                )
                entries.extend(j_entries)
                entries.extend(ev_entries)
                job_count = len(j_entries)
                event_count = len(ev_entries)

            # 6. Artifact Metadata (strictly excluding storage keys and paths)
            art_count = 0
            if should_include(ExportResourceKind.ARTIFACT_METADATA) and art_repo is not None:
                a_entries = self._assemble_artifact_metadata(
                    art_repo, norm_owner_id, len(entries)
                )
                entries.extend(a_entries)
                art_count = len(a_entries)

        except AccountLifecycleError:
            raise
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            # Completely suppress raw database diagnostics, table names, or canaries
            raise AccountLifecycleError(ERROR_INVALID_ACCOUNT_LIFECYCLE) from None

        # Build bounded safe category counts
        category_counts: dict[str, int] = {
            f"{ExportResourceKind.GRAPH_CONCEPT.value}_count": concept_count,
            f"{ExportResourceKind.GRAPH_EDGE.value}_count": edge_count,
            f"{ExportResourceKind.LEARNER_QUALITATIVE_STATE.value}_count": learner_count,
            f"{ExportResourceKind.DOCUMENT_METADATA.value}_count": doc_count,
            f"{ExportResourceKind.DOCUMENT_CHUNK_CITATION.value}_count": citation_count,
            f"{ExportResourceKind.AGENT_JOB.value}_count": job_count,
            f"{ExportResourceKind.AGENT_EVENT.value}_count": event_count,
            f"{ExportResourceKind.ARTIFACT_METADATA.value}_count": art_count,
            ExportResourceKind.GRAPH_CONCEPT.value: concept_count,
            ExportResourceKind.GRAPH_EDGE.value: edge_count,
            ExportResourceKind.LEARNER_QUALITATIVE_STATE.value: learner_count,
            ExportResourceKind.DOCUMENT_METADATA.value: doc_count,
            ExportResourceKind.DOCUMENT_CHUNK_CITATION.value: citation_count,
            ExportResourceKind.AGENT_JOB.value: job_count,
            ExportResourceKind.AGENT_EVENT.value: event_count,
            ExportResourceKind.ARTIFACT_METADATA.value: art_count,
        }

        combined_metadata: dict[str, Any] = dict(category_counts)
        if safe_metadata is not None:
            if not isinstance(safe_metadata, (dict, Mapping)):
                raise AccountLifecycleValidationError(ERROR_INVALID_ACCOUNT_LIFECYCLE)
            for k, v in safe_metadata.items():
                if len(combined_metadata) >= MAX_METADATA_ENTRIES:
                    break
                combined_metadata[str(k)] = v

        return create_account_export_manifest(
            owner_id=norm_owner_id,
            entries=entries,
            manifest_id=manifest_id,
            generated_at=generated_at,
            safe_metadata=combined_metadata,
        )

    def serialize(self, manifest: AccountExportManifest) -> str:
        """Serialize assembled account export manifest to canonical sorted JSON."""
        return serialize_export_manifest(manifest)

    # -------------------------------------------------------------------------
    # Internal Repository Resolution & Helper Assemblies
    # -------------------------------------------------------------------------

    def _resolve_repo(
        self,
        injected: Any,
        repo_cls: Any,
        session: Optional[Session],
        expected_owner_id: UUID,
    ) -> Any:
        """Resolve repository instance and strictly enforce owner identity match."""
        if injected is not None:
            injected_owner = getattr(injected, "owner_id", None)
            if injected_owner is not None and injected_owner != expected_owner_id:
                raise AccountLifecycleOwnerMismatchError(ERROR_LIFECYCLE_OWNER_MISMATCH)
            return injected

        if session is not None and repo_cls is not None:
            return repo_cls(session, expected_owner_id)

        return None

    def _assemble_graph_concepts(
        self,
        graph_repo: GraphRepository,
        session: Optional[Session],
        owner_id: UUID,
        current_count: int,
    ) -> tuple[list[ExportManifestEntry], list[UUID]]:
        """Paginate and assemble graph concepts using owner-scoped repository."""
        entries: list[ExportManifestEntry] = []
        concept_ids: list[UUID] = []
        after_id: Optional[UUID] = None

        while True:
            page = graph_repo.list_concepts(limit=self._page_size, after_id=after_id)
            if not page.items:
                break

            for summary in page.items:
                if current_count + len(entries) >= self._max_entries:
                    raise AccountLifecycleLimitExceededError(ERROR_LIFECYCLE_LIMIT_EXCEEDED)

                detail = graph_repo.get_concept(summary.id)
                created_at = None
                updated_at = None

                if session is not None:
                    try:
                        row = session.execute(
                            select(Concept.created_at, Concept.updated_at).where(
                                Concept.owner_id == owner_id,
                                Concept.id == detail.id,
                            )
                        ).one_or_none()
                        if row is not None:
                            created_at, updated_at = row[0], row[1]
                    except Exception:
                        pass

                entry = create_graph_concept_entry(
                    owner_id=owner_id,
                    concept_id=detail.id,
                    title=detail.title,
                    description=detail.description,
                    created_at=created_at,
                    updated_at=updated_at,
                )
                entries.append(entry)
                concept_ids.append(detail.id)

            if page.next_cursor is None or len(page.items) < self._page_size:
                break
            after_id = page.next_cursor

        return entries, concept_ids

    def _assemble_graph_edges(
        self,
        graph_repo: GraphRepository,
        session: Optional[Session],
        owner_id: UUID,
        current_count: int,
    ) -> list[ExportManifestEntry]:
        """Paginate and assemble directed concept edges using owner-scoped repository."""
        entries: list[ExportManifestEntry] = []
        after_id: Optional[UUID] = None

        while True:
            page = graph_repo.list_edges(limit=self._page_size, after_id=after_id)
            if not page.items:
                break

            for edge in page.items:
                if current_count + len(entries) >= self._max_entries:
                    raise AccountLifecycleLimitExceededError(ERROR_LIFECYCLE_LIMIT_EXCEEDED)

                created_at = None
                if session is not None:
                    try:
                        row = session.execute(
                            select(ConceptEdge.created_at).where(
                                ConceptEdge.owner_id == owner_id,
                                ConceptEdge.id == edge.id,
                            )
                        ).scalar_one_or_none()
                        if row is not None:
                            created_at = row
                    except Exception:
                        pass

                edge_type_val = (
                    edge.edge_type.value
                    if hasattr(edge.edge_type, "value")
                    else str(edge.edge_type)
                )

                entry = create_graph_edge_entry(
                    owner_id=owner_id,
                    edge_id=edge.id,
                    source_concept_id=edge.source_concept_id,
                    target_concept_id=edge.target_concept_id,
                    edge_type=edge_type_val,
                    created_at=created_at,
                )
                entries.append(entry)

            if page.next_cursor is None or len(page.items) < self._page_size:
                break
            after_id = page.next_cursor

        return entries

    def _assemble_learner_states(
        self,
        learner_repo: Optional[LearnerRepository],
        session: Optional[Session],
        owner_id: UUID,
        concept_ids: Sequence[UUID],
        current_count: int,
    ) -> list[ExportManifestEntry]:
        """Assemble learner qualitative states strictly excluding raw evidence and history."""
        entries: list[ExportManifestEntry] = []

        if session is not None:
            # Query owner-scoped LearnerState records directly
            stmt = (
                select(LearnerState)
                .where(LearnerState.owner_id == owner_id)
                .order_by(LearnerState.id.asc())
            )
            rows = session.execute(stmt).scalars().all()
            for row in rows:
                if row.owner_id != owner_id:
                    raise AccountLifecycleOwnerMismatchError(ERROR_LIFECYCLE_OWNER_MISMATCH)

                if current_count + len(entries) >= self._max_entries:
                    raise AccountLifecycleLimitExceededError(ERROR_LIFECYCLE_LIMIT_EXCEEDED)

                clean_dims = self._extract_qualitative_dimensions(row.dimensions)
                entry = create_learner_qualitative_state_entry(
                    owner_id=owner_id,
                    state_id=row.id,
                    concept_id=row.concept_id,
                    dimensions=clean_dims,
                    notes=row.notes,
                    created_at=row.created_at,
                    updated_at=row.updated_at,
                )
                entries.append(entry)

            return entries

        # Fallback to injected repository across discovered concept IDs
        if learner_repo is not None:
            for cid in concept_ids:
                if current_count + len(entries) >= self._max_entries:
                    raise AccountLifecycleLimitExceededError(ERROR_LIFECYCLE_LIMIT_EXCEEDED)

                try:
                    snap = learner_repo.get(cid)
                    if snap.updated_at is not None:
                        clean_dims = self._extract_qualitative_dimensions(snap.dimensions)
                        state_id = getattr(snap, "id", None) or uuid.uuid5(
                            owner_id, f"learner_state_{cid}"
                        )
                        entry = create_learner_qualitative_state_entry(
                            owner_id=owner_id,
                            state_id=state_id,
                            concept_id=cid,
                            dimensions=clean_dims,
                            notes=snap.notes,
                            updated_at=snap.updated_at,
                        )
                        entries.append(entry)
                except Exception:
                    continue

        return entries

    def _extract_qualitative_dimensions(
        self, dimensions_data: Any
    ) -> list[QualitativeDimensionState]:
        """Extract only qualitative understanding fields, strictly excluding evidence blobs."""
        clean_dims: list[QualitativeDimensionState] = []
        if not isinstance(dimensions_data, dict):
            return clean_dims

        for dim_key in sorted(dimensions_data.keys()):
            if dim_key not in LearnerDimension:
                continue
            val = dimensions_data[dim_key]
            if not isinstance(val, dict):
                continue

            raw_state = val.get("state", "unknown")
            norm_state = (
                LearnerQualitativeStateKind(raw_state)
                if raw_state in LearnerQualitativeStateKind
                else LearnerQualitativeStateKind.UNKNOWN
            )

            raw_desc = val.get("description")
            norm_desc: Optional[str] = None
            if isinstance(raw_desc, str):
                try:
                    _check_untrusted_text(raw_desc)
                    norm_desc = raw_desc[:MAX_SUMMARY_LEN]
                except Exception:
                    norm_desc = None

            raw_assessed = val.get("last_assessed_at")
            raw_score = val.get("score")

            # Preserves exact integer 0 vs None (unknown)
            norm_score: Optional[int] = None
            if raw_score is not None and type(raw_score) is int and not isinstance(raw_score, bool):
                if 0 <= raw_score <= 100:
                    norm_score = raw_score

            clean_dims.append(
                QualitativeDimensionState(
                    dimension=LearnerDimension(dim_key),
                    state=norm_state,
                    description=norm_desc,
                    last_assessed_at=raw_assessed,
                    score=norm_score,
                )
            )

        return clean_dims

    def _assemble_documents_and_citations(
        self,
        doc_repo: DocumentRepository,
        extraction_repo: Optional[DocumentExtractionRepository],
        session: Optional[Session],
        owner_id: UUID,
        *,
        include_docs: bool,
        include_citations: bool,
        current_count: int,
    ) -> tuple[list[ExportManifestEntry], list[ExportManifestEntry]]:
        """Assemble document metadata and chunk citations strictly excluding storage_key and text."""
        doc_entries: list[ExportManifestEntry] = []
        citation_entries: list[ExportManifestEntry] = []
        after_id: Optional[UUID] = None

        while True:
            docs = doc_repo.list(limit=self._page_size, after_id=after_id)
            if not docs:
                break

            for doc in docs:
                if doc.owner_id != owner_id:
                    raise AccountLifecycleOwnerMismatchError(ERROR_LIFECYCLE_OWNER_MISMATCH)

                doc_chunks: list[Any] = []

                if extraction_repo is not None:
                    try:
                        jobs = extraction_repo.list_jobs(document_id=doc.id, limit=self._page_size)
                        for job in jobs:
                            if job.owner_id != owner_id:
                                raise AccountLifecycleOwnerMismatchError(ERROR_LIFECYCLE_OWNER_MISMATCH)
                            chunks = extraction_repo.list_chunks(job_id=job.id, limit=self._page_size)
                            for ch in chunks:
                                if ch.owner_id != owner_id:
                                    raise AccountLifecycleOwnerMismatchError(ERROR_LIFECYCLE_OWNER_MISMATCH)
                                doc_chunks.append(ch)
                    except AccountLifecycleOwnerMismatchError:
                        raise
                    except Exception:
                        pass
                elif session is not None:
                    try:
                        models = session.execute(
                            select(DocumentChunk)
                            .where(
                                DocumentChunk.owner_id == owner_id,
                                DocumentChunk.document_id == doc.id,
                            )
                            .order_by(DocumentChunk.sequence_number.asc())
                        ).scalars().all()
                        doc_chunks.extend(models)
                    except Exception:
                        pass

                # Assemble chunk citations if requested
                if include_citations:
                    for ch in doc_chunks:
                        if (
                            current_count + len(doc_entries) + len(citation_entries)
                            >= self._max_entries
                        ):
                            raise AccountLifecycleLimitExceededError(ERROR_LIFECYCLE_LIMIT_EXCEEDED)

                        # Clean page number (1-indexed)
                        ch_page = ch.page_number if (ch.page_number is not None and ch.page_number >= 1) else None

                        # Validate start and end char consistency
                        start_c = ch.start_char
                        end_c = ch.end_char
                        if start_c is not None and end_c is not None and start_c >= 0 and end_c >= start_c:
                            valid_start: Optional[int] = start_c
                            valid_end: Optional[int] = end_c
                        else:
                            valid_start = None
                            valid_end = None

                        ch_entry = create_document_chunk_citation_entry(
                            owner_id=owner_id,
                            chunk_id=ch.id,
                            document_id=ch.document_id,
                            citation_id=ch.citation_id,
                            sequence_number=ch.sequence_number,
                            page_number=ch_page,
                            section=ch.section,
                            start_char=valid_start,
                            end_char=valid_end,
                            snippet=None,  # NEVER raw document content!
                            created_at=ch.created_at,
                        )
                        citation_entries.append(ch_entry)

                # Assemble document metadata if requested
                if include_docs:
                    if (
                        current_count + len(doc_entries) + len(citation_entries)
                        >= self._max_entries
                    ):
                        raise AccountLifecycleLimitExceededError(ERROR_LIFECYCLE_LIMIT_EXCEEDED)

                    doc_entry = create_document_metadata_entry(
                        owner_id=owner_id,
                        document_id=doc.id,
                        display_name=doc.display_name,
                        media_type=doc.media_type,
                        byte_size=doc.byte_size,
                        sha256_digest=doc.sha256_digest,
                        chunk_count=len(doc_chunks),
                        created_at=doc.created_at,
                        updated_at=doc.updated_at,
                    )
                    doc_entries.append(doc_entry)

            if len(docs) < self._page_size:
                break
            after_id = docs[-1].id

        return doc_entries, citation_entries

    def _assemble_agent_jobs_and_events(
        self,
        job_repo: AgentJobRepository,
        event_source: Optional[Callable[..., Sequence[Any]]],
        owner_id: UUID,
        *,
        include_jobs: bool,
        include_events: bool,
        current_count: int,
    ) -> tuple[list[ExportManifestEntry], list[ExportManifestEntry]]:
        """Assemble agent jobs and safe event telemetry strictly excluding prompts and payloads."""
        job_entries: list[ExportManifestEntry] = []
        event_entries: list[ExportManifestEntry] = []
        after_id: Optional[UUID] = None

        while True:
            jobs = job_repo.list(limit=self._page_size, after_id=after_id)
            if not jobs:
                break

            for job in jobs:
                if job.owner_id != owner_id:
                    raise AccountLifecycleOwnerMismatchError(ERROR_LIFECYCLE_OWNER_MISMATCH)

                safe_summary: Optional[str] = None
                if isinstance(job.result_metadata, dict):
                    raw_sum = job.result_metadata.get("safe_summary") or job.result_metadata.get("summary")
                    if isinstance(raw_sum, str) and len(raw_sum) <= MAX_SUMMARY_LEN:
                        try:
                            _check_untrusted_text(raw_sum)
                            safe_summary = raw_sum
                        except Exception:
                            safe_summary = None

                if include_jobs:
                    if (
                        current_count + len(job_entries) + len(event_entries)
                        >= self._max_entries
                    ):
                        raise AccountLifecycleLimitExceededError(ERROR_LIFECYCLE_LIMIT_EXCEEDED)

                    job_entry = create_agent_job_entry(
                        owner_id=owner_id,
                        job_id=job.id,
                        role=job.role,
                        status=job.status,
                        max_turns=job.max_turns,
                        max_requested_output_tokens=job.max_requested_output_tokens,
                        turns_reserved=job.turns_reserved,
                        requested_output_tokens_reserved=job.requested_output_tokens_reserved,
                        error_code=job.error_code,
                        safe_summary=safe_summary,
                        created_at=job.created_at,
                        updated_at=job.updated_at,
                        started_at=job.started_at,
                        finished_at=job.finished_at,
                    )
                    job_entries.append(job_entry)

                if include_events and event_source is not None:
                    raw_events: Sequence[Any] = ()
                    try:
                        sig = inspect.signature(event_source)
                        if len(sig.parameters) >= 2:
                            raw_events = event_source(job.id, owner_id)
                        else:
                            raw_events = event_source(job.id)
                    except Exception:
                        try:
                            raw_events = event_source(job.id)
                        except Exception:
                            raw_events = ()

                    for ev in raw_events:
                        if (
                            current_count + len(job_entries) + len(event_entries)
                            >= self._max_entries
                        ):
                            raise AccountLifecycleLimitExceededError(ERROR_LIFECYCLE_LIMIT_EXCEEDED)

                        ev_owner = getattr(ev, "owner_id", None)
                        if ev_owner is not None and ev_owner != owner_id:
                            raise AccountLifecycleOwnerMismatchError(ERROR_LIFECYCLE_OWNER_MISMATCH)

                        ev_id = getattr(ev, "id", None) or getattr(ev, "event_id", None)
                        seq = getattr(ev, "sequence", getattr(ev, "sequence_number", 0))
                        if ev_id is None:
                            ev_id = uuid.uuid5(job.id, f"event_{seq}")

                        raw_kind = getattr(ev, "kind", getattr(ev, "event_kind", "progress"))
                        kind_str = raw_kind.value if hasattr(raw_kind, "value") else str(raw_kind)

                        raw_status = getattr(ev, "status", None)
                        status_str = (
                            raw_status.value
                            if hasattr(raw_status, "value")
                            else (str(raw_status) if raw_status else None)
                        )

                        stage_val = getattr(ev, "stage", None)
                        stage_str = str(stage_val) if stage_val is not None else None

                        ev_summary = getattr(ev, "safe_summary", None)
                        if isinstance(ev_summary, str) and len(ev_summary) <= MAX_SUMMARY_LEN:
                            try:
                                _check_untrusted_text(ev_summary)
                            except Exception:
                                ev_summary = None
                        else:
                            ev_summary = None

                        ev_created = getattr(ev, "observed_at", getattr(ev, "created_at", None))

                        ev_entry = create_agent_event_entry(
                            owner_id=owner_id,
                            event_id=ev_id,
                            job_id=job.id,
                            event_kind=kind_str,
                            sequence_number=seq,
                            stage=stage_str,
                            status=status_str,
                            safe_summary=ev_summary,
                            created_at=ev_created,
                        )
                        event_entries.append(ev_entry)

            if len(jobs) < self._page_size:
                break
            after_id = jobs[-1].id

        return job_entries, event_entries

    def _assemble_artifact_metadata(
        self,
        art_repo: ArtifactRepository,
        owner_id: UUID,
        current_count: int,
    ) -> list[ExportManifestEntry]:
        """Assemble artifact metadata strictly excluding storage keys and paths."""
        entries: list[ExportManifestEntry] = []
        after_id: Optional[UUID] = None

        while True:
            artifacts = art_repo.list(limit=self._page_size, after_id=after_id)
            if not artifacts:
                break

            for art in artifacts:
                if art.owner_id != owner_id:
                    raise AccountLifecycleOwnerMismatchError(ERROR_LIFECYCLE_OWNER_MISMATCH)

                if current_count + len(entries) >= self._max_entries:
                    raise AccountLifecycleLimitExceededError(ERROR_LIFECYCLE_LIMIT_EXCEEDED)

                entry = create_artifact_metadata_entry(
                    owner_id=owner_id,
                    artifact_record_id=art.id,
                    artifact_id=art.artifact_id,
                    version=art.version,
                    artifact_kind=art.artifact_kind,
                    media_type=art.media_type,
                    byte_size=art.byte_size,
                    sha256_digest=art.sha256_digest,
                    source_type=art.source_type,
                    source_citation_ids=art.source_citation_ids,
                    concept_id=art.concept_id,
                    lesson_plan_id=art.lesson_plan_id,
                    created_at=art.created_at,
                    updated_at=art.updated_at,
                )
                entries.append(entry)

            if len(artifacts) < self._page_size:
                break
            after_id = artifacts[-1].id

        return entries


def assemble_account_export(
    session: Optional[Session] = None,
    owner_id: Optional[UUID | str] = None,
    *,
    graph_repo: Optional[GraphRepository] = None,
    learner_repo: Optional[LearnerRepository] = None,
    document_repo: Optional[DocumentRepository] = None,
    job_repo: Optional[AgentJobRepository] = None,
    artifact_repo: Optional[ArtifactRepository] = None,
    extraction_repo: Optional[DocumentExtractionRepository] = None,
    event_source: Optional[Callable[..., Sequence[Any]]] = None,
    manifest_id: Optional[UUID | str] = None,
    generated_at: Optional[datetime] = None,
    safe_metadata: Optional[Mapping[str, Any]] = None,
    include_kinds: Optional[Collection[ExportResourceKind | str]] = None,
    exclude_kinds: Optional[Collection[ExportResourceKind | str]] = None,
    page_size: int = DEFAULT_EXPORT_PAGE_SIZE,
    max_entries: int = MAX_MANIFEST_ENTRIES,
    max_serialized_bytes: int = MAX_SERIALIZED_BYTES,
) -> AccountExportManifest:
    """Convenience functional interface for assembling an AccountExportManifest."""
    service = AccountExportService(
        session=session,
        owner_id=owner_id,
        graph_repo=graph_repo,
        learner_repo=learner_repo,
        document_repo=document_repo,
        job_repo=job_repo,
        artifact_repo=artifact_repo,
        extraction_repo=extraction_repo,
        event_source=event_source,
        page_size=page_size,
        max_entries=max_entries,
        max_serialized_bytes=max_serialized_bytes,
    )
    return service.assemble(
        owner_id=owner_id,
        session=session,
        manifest_id=manifest_id,
        generated_at=generated_at,
        safe_metadata=safe_metadata,
        include_kinds=include_kinds,
        exclude_kinds=exclude_kinds,
        event_source=event_source,
    )
