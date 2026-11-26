//! Pure, dependency-free backend operation-to-route policy.
//!
//! Encapsulates the narrow set of first-release backend operations and translates
//! each into a validated method, path+query, and bearer requirement.

/// HTTP methods supported by backend operations.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum BackendMethod {
    Get,
    Post,
}

impl BackendMethod {
    #[allow(dead_code)]
    pub(crate) const fn as_str(self) -> &'static str {
        match self {
            Self::Get => "GET",
            Self::Post => "POST",
        }
    }
}

/// Validated route target for an allowed backend operation.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct BackendRoute {
    method: BackendMethod,
    path_and_query: String,
    bearer_required: bool,
}

impl BackendRoute {
    pub(crate) fn method(&self) -> BackendMethod {
        self.method
    }

    pub(crate) fn path_and_query(&self) -> &str {
        &self.path_and_query
    }

    pub(crate) fn bearer_required(&self) -> bool {
        self.bearer_required
    }
}

/// Redacted error unit indicating an invalid backend operation or parameter.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct InvalidBackendOperation;

impl std::fmt::Display for InvalidBackendOperation {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("invalid backend operation")
    }
}

impl std::error::Error for InvalidBackendOperation {}

/// Traversal direction for concept neighborhood queries.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Direction {
    Predecessors,
    Successors,
}

impl Direction {
    pub(crate) const fn as_str(self) -> &'static str {
        match self {
            Self::Predecessors => "predecessors",
            Self::Successors => "successors",
        }
    }
}

/// Edge types supported by graph neighborhood queries.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum EdgeType {
    PrerequisiteOf,
    Implies,
    DerivedFrom,
    Generalizes,
    AnalogousTo,
    AppliedIn,
}

impl EdgeType {
    pub(crate) const fn as_str(self) -> &'static str {
        match self {
            Self::PrerequisiteOf => "prerequisite_of",
            Self::Implies => "implies",
            Self::DerivedFrom => "derived_from",
            Self::Generalizes => "generalizes",
            Self::AnalogousTo => "analogous_to",
            Self::AppliedIn => "applied_in",
        }
    }
}

/// Optional query parameters for concept neighborhood queries.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(crate) struct NeighborhoodQuery<'a> {
    pub(crate) direction: Option<Direction>,
    pub(crate) edge_types: Option<&'a [EdgeType]>,
    pub(crate) max_depth: Option<u8>,
    pub(crate) max_nodes: Option<u16>,
    pub(crate) max_edges: Option<u16>,
}

/// First-release allowed backend operations.
///
/// Intentionally does not derive `Debug` because variants borrow unvalidated
/// strings (`id`, `cursor`) before route validation.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum BackendOperation<'a> {
    Health,
    Login,
    Me,
    Logout,
    ConceptCatalog {
        limit: Option<u16>,
        cursor: Option<&'a str>,
    },
    ConceptDetail {
        id: &'a str,
    },
    ConceptNeighborhood {
        id: &'a str,
        query: NeighborhoodQuery<'a>,
    },
    LearnerDimensions {
        id: &'a str,
    },
    LessonPlanCatalog {
        limit: Option<u16>,
        cursor: Option<&'a str>,
    },
    LessonPlanSubgraph {
        id: &'a str,
        max_nodes: Option<u16>,
        max_edges: Option<u16>,
    },
    DocumentMetadata {
        id: &'a str,
    },
    DocumentContent {
        id: &'a str,
    },
}

fn is_canonical_uuid(id: &str) -> bool {
    let b = id.as_bytes();
    b.len() == 36
        && b.iter().enumerate().all(|(i, &c)| match i {
            8 | 13 | 18 | 23 => c == b'-',
            _ => matches!(c, b'0'..=b'9' | b'a'..=b'f'),
        })
}

fn is_canonical_cursor(cursor: &str) -> bool {
    let b = cursor.as_bytes();
    b.len() == 25
        && b.starts_with(b"v1.")
        && b[3..24]
            .iter()
            .all(|&c| matches!(c, b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_'))
        && matches!(b[24], b'A' | b'Q' | b'g' | b'w')
}

fn append_query_kv(path: &mut String, has_query: &mut bool, key: &str, val: &str) {
    if *has_query {
        path.push('&');
    } else {
        path.push('?');
        *has_query = true;
    }
    path.push_str(key);
    path.push('=');
    path.push_str(val);
}

fn append_bounded_num<T: std::fmt::Display + PartialOrd>(
    path: &mut String,
    has_query: &mut bool,
    key: &str,
    val: Option<T>,
    min: T,
    max: T,
) -> Result<(), InvalidBackendOperation> {
    if let Some(v) = val {
        if v < min || v > max {
            return Err(InvalidBackendOperation);
        }
        append_query_kv(path, has_query, key, &v.to_string());
    }
    Ok(())
}

fn build_catalog_path(
    base: &str,
    limit: Option<u16>,
    cursor: Option<&str>,
) -> Result<String, InvalidBackendOperation> {
    if cursor.is_some_and(|c| !is_canonical_cursor(c)) {
        return Err(InvalidBackendOperation);
    }
    let mut path = String::from(base);
    let mut has_query = false;
    append_bounded_num(&mut path, &mut has_query, "limit", limit, 1, 500)?;
    if let Some(c) = cursor {
        append_query_kv(&mut path, &mut has_query, "cursor", c);
    }
    Ok(path)
}

impl<'a> BackendOperation<'a> {
    /// Translates an allowed backend operation into its validated route policy.
    pub(crate) fn route(&self) -> Result<BackendRoute, InvalidBackendOperation> {
        let (method, path, bearer) = match *self {
            Self::Health => (BackendMethod::Get, String::from("/health"), false),
            Self::Login => (
                BackendMethod::Post,
                String::from("/api/v1/auth/login"),
                false,
            ),
            Self::Me => (BackendMethod::Get, String::from("/api/v1/auth/me"), true),
            Self::Logout => (
                BackendMethod::Post,
                String::from("/api/v1/auth/logout"),
                true,
            ),
            Self::ConceptCatalog { limit, cursor } => (
                BackendMethod::Get,
                build_catalog_path("/api/v1/graph/concepts", limit, cursor)?,
                true,
            ),
            Self::ConceptDetail { id } => {
                if !is_canonical_uuid(id) {
                    return Err(InvalidBackendOperation);
                }
                (
                    BackendMethod::Get,
                    format!("/api/v1/graph/concepts/{id}"),
                    true,
                )
            }
            Self::ConceptNeighborhood { id, query } => {
                if !is_canonical_uuid(id) {
                    return Err(InvalidBackendOperation);
                }
                let mut path = format!("/api/v1/graph/concepts/{id}/neighborhood");
                let mut has_query = false;

                if let Some(direction) = query.direction {
                    append_query_kv(&mut path, &mut has_query, "direction", direction.as_str());
                }

                if let Some(edge_types) = query.edge_types {
                    if edge_types.is_empty() || edge_types.len() > 6 {
                        return Err(InvalidBackendOperation);
                    }
                    let mut edge_types_val = String::with_capacity(80);
                    for (i, &et) in edge_types.iter().enumerate() {
                        if edge_types[..i].contains(&et) {
                            return Err(InvalidBackendOperation);
                        }
                        if i > 0 {
                            edge_types_val.push(',');
                        }
                        edge_types_val.push_str(et.as_str());
                    }
                    append_query_kv(&mut path, &mut has_query, "edge_types", &edge_types_val);
                }

                append_bounded_num(
                    &mut path,
                    &mut has_query,
                    "max_depth",
                    query.max_depth,
                    0,
                    20,
                )?;
                append_bounded_num(
                    &mut path,
                    &mut has_query,
                    "max_nodes",
                    query.max_nodes,
                    1,
                    500,
                )?;
                append_bounded_num(
                    &mut path,
                    &mut has_query,
                    "max_edges",
                    query.max_edges,
                    1,
                    2000,
                )?;

                (BackendMethod::Get, path, true)
            }
            Self::LearnerDimensions { id } => {
                if !is_canonical_uuid(id) {
                    return Err(InvalidBackendOperation);
                }
                (
                    BackendMethod::Get,
                    format!("/api/v1/graph/concepts/{id}/learner"),
                    true,
                )
            }
            Self::LessonPlanCatalog { limit, cursor } => (
                BackendMethod::Get,
                build_catalog_path("/api/v1/lesson-plans", limit, cursor)?,
                true,
            ),
            Self::LessonPlanSubgraph {
                id,
                max_nodes,
                max_edges,
            } => {
                if !is_canonical_uuid(id) {
                    return Err(InvalidBackendOperation);
                }
                let mut path = format!("/api/v1/lesson-plans/{id}/subgraph");
                let mut has_query = false;
                append_bounded_num(&mut path, &mut has_query, "max_nodes", max_nodes, 1, 500)?;
                append_bounded_num(&mut path, &mut has_query, "max_edges", max_edges, 1, 2000)?;
                (BackendMethod::Get, path, true)
            }
            Self::DocumentMetadata { id } => {
                if !is_canonical_uuid(id) {
                    return Err(InvalidBackendOperation);
                }
                (BackendMethod::Get, format!("/api/v1/documents/{id}"), true)
            }
            Self::DocumentContent { id } => {
                if !is_canonical_uuid(id) {
                    return Err(InvalidBackendOperation);
                }
                (
                    BackendMethod::Get,
                    format!("/api/v1/documents/{id}/content"),
                    true,
                )
            }
        };

        Ok(BackendRoute {
            method,
            path_and_query: path,
            bearer_required: bearer,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const VALID_UUID: &str = "550e8400-e29b-41d4-a716-446655440000";
    const VALID_CURSOR: &str = "v1.AAAAAAAAAAAAAAAAAAAAAA";

    #[test]
    fn test_operation_variants_policy() {
        let cases: [(BackendOperation, BackendMethod, &str, bool); 9] = [
            (
                BackendOperation::Health,
                BackendMethod::Get,
                "/health",
                false,
            ),
            (
                BackendOperation::Login,
                BackendMethod::Post,
                "/api/v1/auth/login",
                false,
            ),
            (
                BackendOperation::Me,
                BackendMethod::Get,
                "/api/v1/auth/me",
                true,
            ),
            (
                BackendOperation::Logout,
                BackendMethod::Post,
                "/api/v1/auth/logout",
                true,
            ),
            (
                BackendOperation::ConceptCatalog {
                    limit: None,
                    cursor: None,
                },
                BackendMethod::Get,
                "/api/v1/graph/concepts",
                true,
            ),
            (
                BackendOperation::ConceptDetail { id: VALID_UUID },
                BackendMethod::Get,
                "/api/v1/graph/concepts/550e8400-e29b-41d4-a716-446655440000",
                true,
            ),
            (
                BackendOperation::ConceptNeighborhood {
                    id: VALID_UUID,
                    query: NeighborhoodQuery::default(),
                },
                BackendMethod::Get,
                "/api/v1/graph/concepts/550e8400-e29b-41d4-a716-446655440000/neighborhood",
                true,
            ),
            (
                BackendOperation::LearnerDimensions { id: VALID_UUID },
                BackendMethod::Get,
                "/api/v1/graph/concepts/550e8400-e29b-41d4-a716-446655440000/learner",
                true,
            ),
            (
                BackendOperation::LessonPlanCatalog {
                    limit: None,
                    cursor: None,
                },
                BackendMethod::Get,
                "/api/v1/lesson-plans",
                true,
            ),
        ];

        for (op, expected_method, expected_path, expected_bearer) in cases {
            let route = op.route().expect("valid operation route");
            assert_eq!(route.method(), expected_method);
            assert_eq!(route.path_and_query(), expected_path);
            assert_eq!(route.bearer_required(), expected_bearer);
            assert!(route.path_and_query().starts_with('/'));
            assert!(!route.path_and_query().starts_with("//"));
        }

        for (operation, expected_path) in [
            (
                BackendOperation::DocumentMetadata { id: VALID_UUID },
                "/api/v1/documents/550e8400-e29b-41d4-a716-446655440000",
            ),
            (
                BackendOperation::DocumentContent { id: VALID_UUID },
                "/api/v1/documents/550e8400-e29b-41d4-a716-446655440000/content",
            ),
        ] {
            let route = operation.route().expect("valid document route");
            assert_eq!(route.method(), BackendMethod::Get);
            assert_eq!(route.path_and_query(), expected_path);
            assert!(route.bearer_required());
        }

        assert_eq!(BackendMethod::Get.as_str(), "GET");
        assert_eq!(BackendMethod::Post.as_str(), "POST");
    }

    #[test]
    fn test_catalog_query_emission_and_order() {
        let route = BackendOperation::ConceptCatalog {
            limit: Some(25),
            cursor: None,
        }
        .route()
        .unwrap();
        assert_eq!(route.path_and_query(), "/api/v1/graph/concepts?limit=25");

        let route = BackendOperation::ConceptCatalog {
            limit: None,
            cursor: Some(VALID_CURSOR),
        }
        .route()
        .unwrap();
        assert_eq!(
            route.path_and_query(),
            format!("/api/v1/graph/concepts?cursor={VALID_CURSOR}")
        );

        // Fixed parameter order: limit,cursor
        let route = BackendOperation::ConceptCatalog {
            limit: Some(50),
            cursor: Some(VALID_CURSOR),
        }
        .route()
        .unwrap();
        assert_eq!(
            route.path_and_query(),
            format!("/api/v1/graph/concepts?limit=50&cursor={VALID_CURSOR}")
        );

        let route = BackendOperation::LessonPlanCatalog {
            limit: Some(100),
            cursor: Some("v1.AAAAAAAAAAAAAAAAAAAAAQ"),
        }
        .route()
        .unwrap();
        assert_eq!(
            route.path_and_query(),
            "/api/v1/lesson-plans?limit=100&cursor=v1.AAAAAAAAAAAAAAAAAAAAAQ"
        );
    }

    #[test]
    fn test_neighborhood_all_emitted_fields_canonical_sample() {
        let edge_types = [
            EdgeType::PrerequisiteOf,
            EdgeType::Implies,
            EdgeType::DerivedFrom,
        ];
        let query = NeighborhoodQuery {
            direction: Some(Direction::Predecessors),
            edge_types: Some(&edge_types),
            max_depth: Some(3),
            max_nodes: Some(50),
            max_edges: Some(200),
        };
        let route = BackendOperation::ConceptNeighborhood {
            id: VALID_UUID,
            query,
        }
        .route()
        .unwrap();
        assert_eq!(
            route.path_and_query(),
            format!(
                "/api/v1/graph/concepts/{VALID_UUID}/neighborhood?direction=predecessors&edge_types=prerequisite_of,implies,derived_from&max_depth=3&max_nodes=50&max_edges=200"
            )
        );

        let query_succ = NeighborhoodQuery {
            direction: Some(Direction::Successors),
            ..Default::default()
        };
        let route_succ = BackendOperation::ConceptNeighborhood {
            id: VALID_UUID,
            query: query_succ,
        }
        .route()
        .unwrap();
        assert_eq!(
            route_succ.path_and_query(),
            format!("/api/v1/graph/concepts/{VALID_UUID}/neighborhood?direction=successors")
        );
    }

    #[test]
    fn test_lesson_plan_subgraph_policy_and_query_emission() {
        for (max_nodes, max_edges, query) in [
            (None, None, ""),
            (Some(1), None, "?max_nodes=1"),
            (None, Some(1), "?max_edges=1"),
            (Some(500), Some(2000), "?max_nodes=500&max_edges=2000"),
        ] {
            let route = BackendOperation::LessonPlanSubgraph {
                id: VALID_UUID,
                max_nodes,
                max_edges,
            }
            .route()
            .unwrap();
            assert_eq!(route.method(), BackendMethod::Get);
            assert_eq!(
                route.path_and_query(),
                format!("/api/v1/lesson-plans/{VALID_UUID}/subgraph{query}")
            );
            assert!(route.bearer_required());
        }
    }

    #[test]
    fn test_invalid_uuid_identifiers() {
        let invalid_ids = [
            "../concepts",
            "550e8400-e29b-41d4-a716-44665544000ü",
            "550E8400-E29B-41D4-A716-446655440000",
            "550e8400-e29b-41d4-a716-44665544000g",
            "550e8400e29b41d4a716446655440000",
            "550e8400-e29b-41d4-a716",
            "550e8400-e29b-41d4-a716-4466554400001",
            "550e8400-e29b-41d4-a716-44665544000 ",
            "",
        ];

        for &id in &invalid_ids {
            assert_eq!(
                BackendOperation::ConceptDetail { id }.route(),
                Err(InvalidBackendOperation)
            );
            assert_eq!(
                BackendOperation::LearnerDimensions { id }.route(),
                Err(InvalidBackendOperation)
            );
            assert_eq!(
                BackendOperation::ConceptNeighborhood {
                    id,
                    query: NeighborhoodQuery::default(),
                }
                .route(),
                Err(InvalidBackendOperation)
            );
            assert_eq!(
                BackendOperation::LessonPlanSubgraph {
                    id,
                    max_nodes: None,
                    max_edges: None,
                }
                .route(),
                Err(InvalidBackendOperation)
            );
            assert_eq!(
                BackendOperation::DocumentMetadata { id }.route(),
                Err(InvalidBackendOperation)
            );
            assert_eq!(
                BackendOperation::DocumentContent { id }.route(),
                Err(InvalidBackendOperation)
            );
        }
    }

    #[test]
    fn test_invalid_cursors() {
        let invalid_cursors = [
            "AAAAAAAAAAAAAAAAAAAAAA",     // missing v1. prefix
            "v2.AAAAAAAAAAAAAAAAAAAAAA",  // wrong prefix
            "v1.AAAAAAAAAAAAAAAAAAAA",    // too short (24 chars)
            "v1.AAAAAAAAAAAAAAAAAAAAAAA", // too long (26 chars)
            "v1.AAAAAAAAAAAAAAAAAAAAA!",  // invalid character
            "v1.AAAAAAAAAAAAAAAAAAAAAB",  // 22nd base64 char not in [AQgw]
            "v1.AAAAAAAAAAAAAAAAAAAAAC",  // 22nd base64 char not in [AQgw]
            "v1.AAAAAAAAAAAAAAAAAAAAAü",  // Unicode
            "v1.../../AAAAAAAAAAAAAAQ",   // path traversal
            "",
        ];

        for &cursor in &invalid_cursors {
            assert_eq!(
                BackendOperation::ConceptCatalog {
                    limit: None,
                    cursor: Some(cursor)
                }
                .route(),
                Err(InvalidBackendOperation)
            );
            assert_eq!(
                BackendOperation::LessonPlanCatalog {
                    limit: None,
                    cursor: Some(cursor)
                }
                .route(),
                Err(InvalidBackendOperation)
            );
        }

        // Canonical terminations [A, Q, g, w]
        for term in ["A", "Q", "g", "w"] {
            let cursor = format!("v1.AAAAAAAAAAAAAAAAAAAAA{term}");
            assert!(BackendOperation::ConceptCatalog {
                limit: None,
                cursor: Some(&cursor)
            }
            .route()
            .is_ok());
        }
    }

    #[test]
    fn test_numerical_boundaries() {
        // limit 1..=500
        assert_eq!(
            BackendOperation::ConceptCatalog {
                limit: Some(0),
                cursor: None
            }
            .route(),
            Err(InvalidBackendOperation)
        );
        assert!(BackendOperation::ConceptCatalog {
            limit: Some(1),
            cursor: None
        }
        .route()
        .is_ok());
        assert!(BackendOperation::ConceptCatalog {
            limit: Some(500),
            cursor: None
        }
        .route()
        .is_ok());
        assert_eq!(
            BackendOperation::ConceptCatalog {
                limit: Some(501),
                cursor: None
            }
            .route(),
            Err(InvalidBackendOperation)
        );

        // max_depth 0..=20
        let q = NeighborhoodQuery {
            max_depth: Some(0),
            ..Default::default()
        };
        assert!(BackendOperation::ConceptNeighborhood {
            id: VALID_UUID,
            query: q
        }
        .route()
        .is_ok());

        let q = NeighborhoodQuery {
            max_depth: Some(20),
            ..Default::default()
        };
        assert!(BackendOperation::ConceptNeighborhood {
            id: VALID_UUID,
            query: q
        }
        .route()
        .is_ok());

        let q = NeighborhoodQuery {
            max_depth: Some(21),
            ..Default::default()
        };
        assert_eq!(
            BackendOperation::ConceptNeighborhood {
                id: VALID_UUID,
                query: q
            }
            .route(),
            Err(InvalidBackendOperation)
        );

        // max_nodes 1..=500
        let q = NeighborhoodQuery {
            max_nodes: Some(0),
            ..Default::default()
        };
        assert_eq!(
            BackendOperation::ConceptNeighborhood {
                id: VALID_UUID,
                query: q
            }
            .route(),
            Err(InvalidBackendOperation)
        );

        let q = NeighborhoodQuery {
            max_nodes: Some(1),
            ..Default::default()
        };
        assert!(BackendOperation::ConceptNeighborhood {
            id: VALID_UUID,
            query: q
        }
        .route()
        .is_ok());

        let q = NeighborhoodQuery {
            max_nodes: Some(500),
            ..Default::default()
        };
        assert!(BackendOperation::ConceptNeighborhood {
            id: VALID_UUID,
            query: q
        }
        .route()
        .is_ok());

        let q = NeighborhoodQuery {
            max_nodes: Some(501),
            ..Default::default()
        };
        assert_eq!(
            BackendOperation::ConceptNeighborhood {
                id: VALID_UUID,
                query: q
            }
            .route(),
            Err(InvalidBackendOperation)
        );

        // max_edges 1..=2000
        let q = NeighborhoodQuery {
            max_edges: Some(0),
            ..Default::default()
        };
        assert_eq!(
            BackendOperation::ConceptNeighborhood {
                id: VALID_UUID,
                query: q
            }
            .route(),
            Err(InvalidBackendOperation)
        );

        let q = NeighborhoodQuery {
            max_edges: Some(1),
            ..Default::default()
        };
        assert!(BackendOperation::ConceptNeighborhood {
            id: VALID_UUID,
            query: q
        }
        .route()
        .is_ok());

        let q = NeighborhoodQuery {
            max_edges: Some(2000),
            ..Default::default()
        };
        assert!(BackendOperation::ConceptNeighborhood {
            id: VALID_UUID,
            query: q
        }
        .route()
        .is_ok());

        let q = NeighborhoodQuery {
            max_edges: Some(2001),
            ..Default::default()
        };
        assert_eq!(
            BackendOperation::ConceptNeighborhood {
                id: VALID_UUID,
                query: q
            }
            .route(),
            Err(InvalidBackendOperation)
        );

        for (max_nodes, max_edges) in [
            (Some(0), None),
            (Some(501), None),
            (None, Some(0)),
            (None, Some(2001)),
        ] {
            assert_eq!(
                BackendOperation::LessonPlanSubgraph {
                    id: VALID_UUID,
                    max_nodes,
                    max_edges
                }
                .route(),
                Err(InvalidBackendOperation)
            );
        }
    }

    #[test]
    fn test_neighborhood_edge_type_constraints() {
        // Empty slice rejected
        let q = NeighborhoodQuery {
            edge_types: Some(&[]),
            ..Default::default()
        };
        assert_eq!(
            BackendOperation::ConceptNeighborhood {
                id: VALID_UUID,
                query: q
            }
            .route(),
            Err(InvalidBackendOperation)
        );

        // Duplicate adjacent rejected
        let dup_adj = [EdgeType::Implies, EdgeType::Implies];
        let q = NeighborhoodQuery {
            edge_types: Some(&dup_adj),
            ..Default::default()
        };
        assert_eq!(
            BackendOperation::ConceptNeighborhood {
                id: VALID_UUID,
                query: q
            }
            .route(),
            Err(InvalidBackendOperation)
        );

        // Duplicate non-adjacent rejected
        let dup_non_adj = [
            EdgeType::PrerequisiteOf,
            EdgeType::Implies,
            EdgeType::PrerequisiteOf,
        ];
        let q = NeighborhoodQuery {
            edge_types: Some(&dup_non_adj),
            ..Default::default()
        };
        assert_eq!(
            BackendOperation::ConceptNeighborhood {
                id: VALID_UUID,
                query: q
            }
            .route(),
            Err(InvalidBackendOperation)
        );

        // More than six types rejected
        let seven = [
            EdgeType::PrerequisiteOf,
            EdgeType::Implies,
            EdgeType::DerivedFrom,
            EdgeType::Generalizes,
            EdgeType::AnalogousTo,
            EdgeType::AppliedIn,
            EdgeType::Implies,
        ];
        let q = NeighborhoodQuery {
            edge_types: Some(&seven),
            ..Default::default()
        };
        assert_eq!(
            BackendOperation::ConceptNeighborhood {
                id: VALID_UUID,
                query: q
            }
            .route(),
            Err(InvalidBackendOperation)
        );

        // All six distinct types accepted with preserved order
        let all_six = [
            EdgeType::AppliedIn,
            EdgeType::AnalogousTo,
            EdgeType::Generalizes,
            EdgeType::DerivedFrom,
            EdgeType::Implies,
            EdgeType::PrerequisiteOf,
        ];
        let q = NeighborhoodQuery {
            edge_types: Some(&all_six),
            ..Default::default()
        };
        let route = BackendOperation::ConceptNeighborhood {
            id: VALID_UUID,
            query: q,
        }
        .route()
        .unwrap();
        assert_eq!(
            route.path_and_query(),
            format!(
                "/api/v1/graph/concepts/{VALID_UUID}/neighborhood?edge_types=applied_in,analogous_to,generalizes,derived_from,implies,prerequisite_of"
            )
        );
    }

    #[test]
    fn test_error_formatting() {
        assert_eq!(
            InvalidBackendOperation.to_string(),
            "invalid backend operation"
        );
    }
}
