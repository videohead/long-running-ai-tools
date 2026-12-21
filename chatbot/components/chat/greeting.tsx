import { motion } from "framer-motion";

// Product-facing greeting for the empty-chat state. Keeps the human oriented
// on the two things that make this chat different from a plain assistant:
//
// 1. Project taxonomy: a request containing @<project-id> (or an alias)
//    anchors the work to that project's profile (root, architecture, runtime,
//    validation strategy). Profiles live in agent-framework-service's
//    project_profiles.py; keep this list in sync with PROJECT_PROFILES.
// 2. Durable execution: host work (reading/editing files, running commands,
//    multi-step implementation) is delegated to the Agent Framework harness,
//    which survives this page closing and reports live progress on the
//    delegation card. The /durable prefix forces that path explicitly.
//
// Design follows the existing motion language (framer-motion staggered fade +
// rise) so the greeting does not fight the rest of the empty state.

const PROJECTS: Array<{ tag: string; label: string }> = [
  { label: "Songwriting & music", tag: "@songbrain" },
  { label: "Audio synthesis", tag: "@audiobrain" },
  { label: "Video tooling", tag: "@videobrain" },
  { label: "Interactive narrative", tag: "@worldgraphstudio" },
  { label: "Real-time audio DSP", tag: "@morphazoid" },
  { label: "Systems control", tag: "@controlbrain" },
  { label: "Casual games menu", tag: "@little-games" },
  { label: "Play platform specs", tag: "@play-platform" },
];

export const Greeting = () => (
  <div className="flex flex-col items-center px-4" key="overview">
    <motion.div
      animate={{ opacity: 1, y: 0 }}
      className="text-center font-semibold text-2xl tracking-tight text-foreground md:text-3xl"
      initial={{ opacity: 0, y: 10 }}
      transition={{ delay: 0.35, duration: 0.5, ease: [0.22, 1, 0.36, 1] }}
    >
      What can I help with?
    </motion.div>
    <motion.div
      animate={{ opacity: 1, y: 0 }}
      className="mt-3 max-w-[560px] text-center text-muted-foreground/80 text-sm"
      initial={{ opacity: 0, y: 10 }}
      transition={{ delay: 0.5, duration: 0.5, ease: [0.22, 1, 0.36, 1] }}
    >
      Ask a question, or delegate host project work &mdash; reading, editing,
      building, and validating real projects through the Agent Framework
      harness. Durable tasks keep running after you close this page and report
      live progress on their card.
    </motion.div>

    <motion.div
      animate={{ opacity: 1, y: 0 }}
      className="mt-5 flex w-full max-w-[560px] flex-col gap-2"
      initial={{ opacity: 0, y: 10 }}
      transition={{ delay: 0.65, duration: 0.5, ease: [0.22, 1, 0.36, 1] }}
    >
      <div className="text-center text-[11px] font-medium tracking-wide text-muted-foreground/60 uppercase">
        Project taxonomy
      </div>
      <div className="flex flex-wrap justify-center gap-1.5">
        {PROJECTS.map((project) => (
          <span
            className="rounded-md border border-border/50 bg-muted/40 px-2 py-0.5 text-xs text-muted-foreground"
            key={project.tag}
            title={`Anchor this request to ${project.label}`}
          >
            <span className="font-medium text-foreground/80">
              {project.tag}
            </span>{" "}
            &middot; {project.label}
          </span>
        ))}
      </div>
      <div className="text-center text-[11px] text-muted-foreground/60">
        Include a tag in your request to anchor it to that project&rsquo;s root,
        architecture, and validation strategy.
      </div>

      <div className="mt-2 grid gap-1.5 sm:grid-cols-2">
        <div className="rounded-lg border border-border/50 bg-muted/30 px-3 py-2">
          <div className="text-xs font-medium text-foreground/80">
            <code className="rounded bg-muted px-1 py-0.5 text-[11px]">
              @worldgraphstudio review the docs
            </code>
          </div>
          <div className="mt-1 text-[11px] text-muted-foreground/70">
            Tagged request: scoped to that project&rsquo;s profile and memory.
          </div>
        </div>
        <div className="rounded-lg border border-border/50 bg-muted/30 px-3 py-2">
          <div className="text-xs font-medium text-foreground/80">
            <code className="rounded bg-muted px-1 py-0.5 text-[11px]">
              /durable refactor the audio pipeline
            </code>
          </div>
          <div className="mt-1 text-[11px] text-muted-foreground/70">
            Forces durable execution: hours-long, checkpointed, survives
            refresh.
          </div>
        </div>
      </div>
    </motion.div>
  </div>
);
