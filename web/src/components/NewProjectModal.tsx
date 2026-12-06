import { useState, type FormEvent } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  FolderPlus,
  GitBranch,
  ShieldCheck,
  TerminalWindow,
  X,
} from "@phosphor-icons/react";
import { createProject } from "../api";
import type { ProjectSummary, WorkflowCollection } from "../types";

export function NewProjectModal({
  open,
  projectsDir,
  onClose,
  onCreated,
}: {
  open: boolean;
  projectsDir: string;
  onClose: () => void;
  onCreated: (result: {
    project: ProjectSummary;
    workflows: WorkflowCollection;
  }) => void;
}) {
  const [name, setName] = useState("");
  const [policyProfile, setPolicyProfile] = useState<"standard" | "local_only">(
    "standard",
  );
  const [initGit, setInitGit] = useState(true);
  const [checkCommandsText, setCheckCommandsText] = useState("");
  const [allowedAccountsText, setAllowedAccountsText] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const previewSlug = name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9._-]+/g, "-")
    .replace(/^-+|-+$/g, "");

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) {
      setError("Project name is required.");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const checkCommands = checkCommandsText
        .split(/\r?\n|,/)
        .map((c) => c.trim())
        .filter(Boolean);
      const allowedAccounts = allowedAccountsText
        .split(",")
        .map((a) => a.trim())
        .filter(Boolean);

      const res = await createProject({
        name: trimmed,
        init_git: initGit,
        policy_profile: policyProfile,
        allowed_accounts: allowedAccounts,
        check_commands: checkCommands,
      });
      setName("");
      setCheckCommandsText("");
      setAllowedAccountsText("");
      onCreated(res);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AnimatePresence>
      {open && (
        <motion.div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-xs dark:bg-black/75"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.14 }}
          onClick={onClose}
        >
          <motion.div
            role="dialog"
            aria-modal="true"
            aria-label="New Project"
            className="w-full max-w-lg rounded-xl border border-zinc-200 bg-white shadow-2xl dark:border-zinc-800 dark:bg-zinc-950"
            initial={{ opacity: 0, scale: 0.97, y: 6 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.97, y: 6 }}
            transition={{ duration: 0.16 }}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-zinc-200 px-5 py-3.5 dark:border-zinc-800/80">
              <div className="flex items-center gap-2.5">
                <FolderPlus className="h-4 w-4 text-emerald-500 dark:text-emerald-400" weight="duotone" />
                <h2 className="text-sm font-medium tracking-tight text-zinc-900 dark:text-zinc-100">
                  Create Project
                </h2>
              </div>
              <button
                type="button"
                onClick={onClose}
                aria-label="Close modal"
                className="rounded-md p-1 text-zinc-500 transition-colors hover:bg-zinc-100 hover:text-zinc-900 dark:hover:bg-zinc-900 dark:hover:text-zinc-200"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <form onSubmit={handleSubmit} className="space-y-4 px-5 py-4">
              {error && (
                <div className="rounded-md border border-rose-300 bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
                  {error}
                </div>
              )}

              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                  Project Name
                </label>
                <input
                  type="text"
                  autoFocus
                  placeholder="billing-service"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  className="mt-1.5 w-full rounded-lg border border-zinc-300 bg-zinc-50 px-3 py-2 text-sm text-zinc-900 placeholder-zinc-400 focus:border-emerald-500 focus:outline-none dark:border-zinc-800 dark:bg-zinc-900/70 dark:text-zinc-100 dark:placeholder-zinc-600"
                />
                <p className="mt-1.5 truncate font-mono text-[11px] text-zinc-500">
                  {projectsDir}/{previewSlug || "<project-name>"}
                </p>
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label className="flex items-center gap-1.5 text-xs font-medium text-zinc-700 dark:text-zinc-300">
                    <ShieldCheck className="h-3.5 w-3.5 text-zinc-500 dark:text-zinc-400" />
                    Policy Profile
                  </label>
                  <select
                    value={policyProfile}
                    onChange={(e) =>
                      setPolicyProfile(
                        e.target.value as "standard" | "local_only",
                      )
                    }
                    className="mt-1.5 w-full rounded-lg border border-zinc-300 bg-zinc-50 px-2.5 py-2 text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none dark:border-zinc-800 dark:bg-zinc-900/70 dark:text-zinc-100"
                  >
                    <option value="standard">Standard (Free-first + CLI)</option>
                    <option value="local_only">Local Only (Air-gapped)</option>
                  </select>
                </div>

                <div className="flex flex-col justify-end">
                  <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-zinc-200 bg-zinc-50 px-3 py-2 text-xs text-zinc-700 hover:border-zinc-300 dark:border-zinc-800 dark:bg-zinc-900/40 dark:text-zinc-300 dark:hover:border-zinc-700">
                    <input
                      type="checkbox"
                      checked={initGit}
                      onChange={(e) => setInitGit(e.target.checked)}
                      className="rounded border-zinc-300 bg-white text-emerald-500 focus:ring-0 dark:border-zinc-700 dark:bg-zinc-950"
                    />
                    <GitBranch className="h-3.5 w-3.5 text-zinc-500 dark:text-zinc-400" />
                    <span>Initialize Git + initial commit</span>
                  </label>
                </div>
              </div>

              <div>
                <label className="flex items-center gap-1.5 text-xs font-medium text-zinc-700 dark:text-zinc-300">
                  <TerminalWindow className="h-3.5 w-3.5 text-zinc-500 dark:text-zinc-400" />
                  Verification Check Commands
                </label>
                <textarea
                  rows={2}
                  placeholder="pytest&#10;npm test"
                  value={checkCommandsText}
                  onChange={(e) => setCheckCommandsText(e.target.value)}
                  className="mt-1.5 w-full rounded-lg border border-zinc-300 bg-zinc-50 px-3 py-2 font-mono text-xs text-zinc-900 placeholder-zinc-400 focus:border-emerald-500 focus:outline-none dark:border-zinc-800 dark:bg-zinc-900/70 dark:text-zinc-200 dark:placeholder-zinc-600"
                />
                <p className="mt-1 text-[11px] text-zinc-500">
                  Used by Check gates in your Feature and Bugfix workflows.
                </p>
              </div>

              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                  Allowed Accounts (optional, comma-separated)
                </label>
                <input
                  type="text"
                  placeholder="free-tier, work-claude"
                  value={allowedAccountsText}
                  onChange={(e) => setAllowedAccountsText(e.target.value)}
                  className="mt-1.5 w-full rounded-lg border border-zinc-300 bg-zinc-50 px-3 py-2 text-xs text-zinc-900 placeholder-zinc-400 focus:border-emerald-500 focus:outline-none dark:border-zinc-800 dark:bg-zinc-900/70 dark:text-zinc-200 dark:placeholder-zinc-600"
                />
              </div>

              <div className="flex items-center justify-between border-t border-zinc-200 pt-3.5 dark:border-zinc-800/80">
                <span className="text-[11px] text-zinc-500">
                  Seeds starter Feature &amp; Bugfix BPMN workflows automatically.
                </span>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={onClose}
                    className="rounded-lg border border-zinc-200 px-3 py-1.5 text-xs font-medium text-zinc-700 hover:bg-zinc-100 dark:border-zinc-800 dark:text-zinc-300 dark:hover:bg-zinc-900"
                  >
                    Cancel
                  </button>
                  <button
                    type="submit"
                    disabled={submitting}
                    className="rounded-lg bg-emerald-500 px-3.5 py-1.5 text-xs font-medium text-zinc-950 transition-colors hover:bg-emerald-400 disabled:opacity-50"
                  >
                    {submitting ? "Creating..." : "Create Project"}
                  </button>
                </div>
              </div>
            </form>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
