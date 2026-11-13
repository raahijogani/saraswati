export default function App(): JSX.Element {
  return (
    <div className="flex h-screen w-screen flex-col bg-background text-foreground font-serif selection:bg-accent/30 selection:text-foreground">
      {/* Top Application Header */}
      <header className="flex h-10 items-center justify-between border-b border-foreground/20 px-4 text-xs tracking-wider">
        <span className="font-bold text-accent">SARASWATI</span>
        <span className="text-foreground/60">Startup: No lesson plan selected</span>
      </header>

      {/* Main Workspace: Split between Left (Lesson Plans) and Center (Knowledge Graph) */}
      <main className="flex flex-1 min-h-0 overflow-hidden">
        {/* Left: Lesson Plans Panel Placeholder */}
        <section
          aria-labelledby="lesson-plans-heading"
          className="w-72 shrink-0 border-r border-foreground/20 p-4 flex flex-col justify-between"
        >
          <div>
            <h2
              id="lesson-plans-heading"
              className="text-xs uppercase tracking-widest text-accent font-bold mb-3"
            >
              Lesson Plans
            </h2>
            <div className="border border-dashed border-foreground/20 p-3 rounded text-xs text-foreground/60">
              No lesson plans yet. Request a topic below to begin.
            </div>
          </div>
          <div className="text-[11px] text-foreground/40 font-mono">
            Empty placeholder
          </div>
        </section>

        {/* Center: Knowledge Graph Overview Placeholder */}
        <section
          aria-labelledby="knowledge-graph-heading"
          className="flex-1 p-4 flex flex-col items-center justify-center border-foreground/20"
        >
          <div className="max-w-md text-center">
            <h2
              id="knowledge-graph-heading"
              className="text-xs uppercase tracking-widest text-accent font-bold mb-2"
            >
              Knowledge Graph
            </h2>
            <p className="text-xs text-foreground/70 mb-4">
              Knowledge graph overview is empty. Select or create a lesson plan
              to visualize concepts and learner mastery.
            </p>
            <div className="h-32 w-full border border-dashed border-foreground/20 rounded flex items-center justify-center text-xs text-foreground/40 font-mono">
              [ Graph canvas placeholder ]
            </div>
          </div>
        </section>
      </main>

      {/* Bottom: Learning Request and Document Upload Input Area */}
      <footer className="border-t border-foreground/20 p-4 bg-background">
        <form onSubmit={(e) => e.preventDefault()} className="space-y-3">
          <div>
            <label
              htmlFor="learning-request"
              className="block text-xs uppercase tracking-wider text-accent font-bold mb-1"
            >
              Lesson Plan Request
            </label>
            <input
              id="learning-request"
              type="text"
              readOnly
              placeholder="Enter a concept to learn (e.g., Eigenvectors, Gradient Descent)..."
              className="w-full bg-background border border-foreground/30 rounded px-3 py-2 text-xs text-foreground placeholder-foreground/40 focus:outline-none focus:border-accent focus:ring-1 focus:ring-accent"
            />
          </div>

          <div>
            <label
              htmlFor="document-upload"
              className="block text-xs uppercase tracking-wider text-accent font-bold mb-1"
            >
              Upload Supporting Documents
            </label>
            <input
              id="document-upload"
              type="file"
              disabled
              className="block w-full text-xs text-foreground/50 file:mr-3 file:py-1.5 file:px-3 file:rounded file:border file:border-foreground/20 file:bg-foreground/5 file:text-foreground file:text-xs file:font-serif focus:outline-none focus:ring-1 focus:ring-accent"
            />
          </div>
        </form>
      </footer>
    </div>
  );
}
