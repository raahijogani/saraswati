# Saraswati product specifications

This document describes the planned application, not currently implemented
functionality. See [README.md](README.md) for the overview and
[AGENTS.md](AGENTS.md) for contributor guidance.

## 1. Learning experience

### Goals and planning

- The user can request a topic to learn or upload documents to understand and
  learn from.
- The system generates a lesson plan consisting of concept nodes connected by
  directed edges in a knowledge graph, built by the iterative pipeline below.
- Teaching probes the edge of the user's understanding and targets concepts they
  struggle with, progressing toward the final goal with minimal repetition of
  material they already know.
- Content should be grounded in uploaded documents and online searches rather
  than generated without sources.
- The system follows the plan generated during planning. The plan may change at
  the user's request or when a gap in understanding requires a detour.

#### Plan generation pipeline

- **Target node.** Every plan is built toward a single final knowledge node:
  either the concept the user explicitly requested to learn, or a concept
  extracted from documents the user uploaded.
- **Iterative backward construction.** Starting from the final node, the system
  generates the lesson subgraph over several iterations, working backwards: each
  iteration adds the prerequisite and supporting concepts of the current
  frontier, connected by directed edges, until the frontier reaches material the
  user already understands.
- **Locating the edge of knowledge.** A node is treated as already known when
  the user's existing knowledge graph and learner-model data say so. Where those
  data are missing or uncertain, the system asks the user questions to find the
  edge of their knowledge and updates the knowledge graph and learner model with
  what it learns.
- **Resulting plan.** The lesson subgraph starts at the user's edge of knowledge
  — the identified gaps — and ends at the final node, so teaching begins at what
  the user does not yet know and ends at the concept they requested.
- **Pruning.** Before the plan is finalized, the whole subgraph is pruned: nodes
  unnecessary for the objective of teaching the user the contents of the final
  node are removed, and redundant nodes are merged.

### Assessment

- Probing and post-lesson quizzes can use multiple-choice or free-response
  questions.
- Both formats must allow the user to elaborate on the thinking process behind
  an answer.
- The thinking process matters more than the answer itself.

## 2. Backend and deployment

- Keep the backend and its supporting services inside Docker.
- For initial testing, run a local backend container and a local Tauri frontend.
- The backend must also be deployable in Docker on a server, with the frontend
  able to connect remotely.
- The initial remote deployment runs behind an Nginx TLS reverse proxy. Its DNS
  name is resolved through Tailscale DNS, and access is restricted to devices in
  the Tailscale mesh. Do not expose a public listener as a deployment default.
- Keep the API on loopback or a private Docker network behind the proxy. Trust
  forwarded headers only from explicitly configured proxy addresses. Tailnet
  membership does not replace application authentication, and clients must still
  validate the server certificate; never disable TLS verification.

### Account access

- Use opaque, revocable server-side sessions, storing only session-token hashes
  in PostgreSQL. Hash passwords with Argon2id and keep desktop session credentials
  in the operating system's secure credential store, not browser local storage.
- Initially support first-account bootstrap, then disable public registration.
  Gate bootstrap with an operator-supplied one-time secret and consume bootstrap
  state atomically and durably, so concurrent requests cannot claim multiple
  first accounts and deleting users does not reopen registration.
- Share authentication-attempt limits in PostgreSQL so protection is consistent
  across API processes and survives API restarts. Use short-lived hashed subject
  keys and bounded cleanup rather than introducing Redis or a paid service.
- Refuse API startup when required database configuration is missing or invalid,
  or authentication settings are malformed. Report constant, redacted errors.
  An absent bootstrap secret is valid and disables bootstrap; transient database
  outages are request-time failures, not configuration errors. Construct database
  resources lazily without import-time connections.
- These are implementation requirements, not a claim that authentication or
  tailnet deployment is already implemented or verified.

### User data

Each user has an account with a knowledge graph, learner-model data, and
associated documents and artifacts.

#### Knowledge graph

- Each lesson plan has a subgraph.
- Nodes in one lesson-plan subgraph may connect to nodes in other subgraphs.
- Supported directed edge types:
  - `prerequisite_of`
  - `implies`
  - `derived_from`
  - `generalizes`
  - `analogous_to`
  - `applied_in`

#### Learner model

Each node has a description of the user's understanding across the following
dimensions, where applicable to the concept:

- Recognition
- Conceptual intuition
- Formal derivation
- Problem solving
- Retention

#### Documents and artifacts

- User-uploaded documents
- Generated documents
- Diagrams
- Interactive demonstrations
- Animated visualizations

## 3. AI integration

- Initially support a simple chat-completion API.
- Later, aim to support signing in with an OpenAI subscription, possibly through
  OAuth.
- Separate tasks into subagents so that no individual session consumes too much
  context.
- Subagents must be able to communicate and share learner and knowledge-graph
  information.
- Provide efficient ways to query the graph, accounting for potentially large
  learner-model data on each node.
- Relevant subagents need access to user-uploaded documents and online searches.

## 4. Frontend

### Interaction and visual design

- Use a very minimal, terminal-like interface.
- Base interaction on Vim-style keybindings.
- Provide a hints option showing key sequences for jumping to windows or fields.
- Use Computer Modern as the only font.

Use the following palette throughout the application:

| Role | Color |
| --- | --- |
| Background | `#1a1b26` |
| Foreground | `#c0caf5` |
| Accent/highlight | `#ff9e64` |
| Correct answer | `#9ece6a` |
| Incorrect answer | `#f7768e` |

Green and red are reserved for right/wrong answer feedback. No other colors
should be used.

### Planned stack

| Purpose | Technology |
| --- | --- |
| Desktop shell | Tauri |
| UI | React |
| Styling | Tailwind |
| Components | shadcn/ui + Radix |
| Command palette | cmdk |
| Math rendering | KaTeX |
| Plotting | plotly.js |
| Graph visualization | cytoscape.js |
| Agent-generated components | openui |
| Custom widgets | Sandboxed iframes |
| Animations | Manim worker |

### Panels

#### Lesson plans

List the lesson plans the user is currently working through and provide an
option to create a new one.

#### Lesson-plan graph

- Show the current lesson plan as a graph, which need not be linear.
- Support concepts with multiple prerequisites. Ideally, traversal lets the user
  learn all prerequisites before moving on to a dependent concept.
- Allow selecting a node to inspect its description, associated documents, and
  learner model in a side pane built into the graph panel.

#### Knowledge-graph overview

- Show the user's entire knowledge graph in a minimal interface that looks
  almost identical to the lesson-plan graph.
- Potential options include hierarchical node organization and highlighting
  nodes associated with a lesson plan when that plan is hovered over in the
  lesson-plans panel.

#### Main teaching panel

Present teaching content and probe the user's understanding.

#### Status bar

Show relevant information such as:

- Token usage
- Current lesson plan
- Current node
- Context usage for each running subagent, implicitly showing the subagent count

### Layouts

#### Startup: no lesson plan selected

- Left: lesson-plans panel.
- Center: knowledge-graph overview.
- Bottom: a text field for entering a lesson-plan request and uploading documents.

#### Learning: lesson plan selected

- Left: lesson-plans panel remains visible.
- Center: main teaching panel replaces the knowledge-graph overview.
- Bottom: lesson-plan graph.

The lesson-plan graph must show the user's current position and change node
appearance to reflect understanding. Selecting a node shows its details and
mastery across the learner-model dimensions.

For nodes with existing artifacts, the bottom panel lets the user open those
artifacts in the main teaching panel and quickly return to the current lesson.
The main teaching panel can also be split so past artifacts remain available as
references while the user works on the current lesson.
