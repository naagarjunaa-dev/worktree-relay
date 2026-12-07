import { useEffect, useMemo, useState, type ChangeEvent, type FormEvent } from "react";
import {
  ArrowsLeftRight,
  Camera,
  CheckCircle,
  Globe,
  ShieldCheck,
  UploadSimple,
  UsersThree,
  Warning,
} from "@phosphor-icons/react";
import {
  captureJobScreenshot,
  fetchAuthenticatedImageBlobUrl,
  fetchProjectPolicy,
  signoffJobOwnership,
  updateProjectPolicy,
  uploadJobScreenshot,
} from "../api";
import type { OwnershipEvaluation, ProjectPolicy, ScreenshotItem } from "../types";

function AuthScreenshotImg({
  imageUrl,
  alt,
  className,
}: {
  imageUrl: string;
  alt: string;
  className?: string;
}) {
  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    let objectUrl: string | null = null;
    setFailed(false);
    void fetchAuthenticatedImageBlobUrl(imageUrl)
      .then((url) => {
        if (!active) {
          URL.revokeObjectURL(url);
          return;
        }
        objectUrl = url;
        setBlobUrl(url);
      })
      .catch(() => {
        if (active) setFailed(true);
      });
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [imageUrl]);

  if (failed) {
    return (
      <div className="flex h-36 items-center justify-center bg-zinc-100 text-[11px] text-zinc-500 dark:bg-zinc-900">
        Image unavailable
      </div>
    );
  }
  if (!blobUrl) {
    return <div className="h-36 animate-pulse bg-zinc-200 dark:bg-zinc-900" />;
  }
  return <img src={blobUrl} alt={alt} className={className} />;
}

export function ScreenshotsReviewPanel({
  jobId,
  screenshots,
  offline,
  onUpdated,
}: {
  jobId: string;
  screenshots: ScreenshotItem[];
  offline: boolean;
  onUpdated: () => Promise<void> | void;
}) {
  const [phase, setPhase] = useState<"before" | "after">("after");
  const [label, setLabel] = useState("");
  const [viewport, setViewport] = useState("1280x800");
  const [captureUrl, setCaptureUrl] = useState("http://127.0.0.1:5173");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [comparePct, setComparePct] = useState(50);

  const latestBefore = useMemo(
    () => [...screenshots].reverse().find((s) => s.phase === "before") ?? null,
    [screenshots],
  );
  const latestAfter = useMemo(
    () => [...screenshots].reverse().find((s) => s.phase === "after") ?? null,
    [screenshots],
  );

  async function handleFileSelect(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file || offline) return;
    setBusy(true);
    setError(null);
    try {
      const dataUrl = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result ?? ""));
        reader.onerror = () => reject(new Error("Could not read selected file"));
        reader.readAsDataURL(file);
      });
      await uploadJobScreenshot(jobId, {
        phase,
        label: label.trim() || file.name,
        viewport,
        image_base64: dataUrl,
      });
      setLabel("");
      await onUpdated();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to upload screenshot");
    } finally {
      setBusy(false);
      e.target.value = "";
    }
  }

  async function handleUrlCapture(e: FormEvent) {
    e.preventDefault();
    if (offline || !captureUrl.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await captureJobScreenshot(jobId, {
        phase,
        url: captureUrl.trim(),
        label: label.trim(),
        viewport,
      });
      setLabel("");
      await onUpdated();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to capture URL screenshot");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 font-medium text-zinc-800 dark:text-zinc-200">
          <Camera className="h-3.5 w-3.5 text-emerald-500 dark:text-emerald-400" />
          <span>UI Before / After Screenshot Review</span>
        </div>
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <select
            aria-label="Screenshot Phase"
            disabled={offline || busy}
            value={phase}
            onChange={(e) => setPhase(e.target.value as "before" | "after")}
            className="rounded border border-zinc-300 bg-white px-2 py-0.5 text-zinc-800 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-200"
          >
            <option value="before">Before</option>
            <option value="after">After</option>
          </select>
          <input
            type="text"
            disabled={offline || busy}
            value={label}
            onChange={(e) => setLabel(e.target.value)}
            placeholder="Optional label"
            className="w-28 rounded border border-zinc-300 bg-white px-2 py-0.5 text-zinc-800 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-200"
          />
          <input
            type="text"
            disabled={offline || busy}
            value={viewport}
            onChange={(e) => setViewport(e.target.value)}
            placeholder="1280x800"
            className="w-20 rounded border border-zinc-300 bg-white px-2 py-0.5 font-mono text-zinc-800 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-200"
          />
          <label
            className={`inline-flex cursor-pointer items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-0.5 font-medium text-emerald-700 hover:bg-emerald-500/20 dark:text-emerald-300 ${
              offline || busy ? "pointer-events-none opacity-40" : ""
            }`}
          >
            <UploadSimple className="h-3 w-3" />
            <span>{busy ? "Uploading..." : "Upload Image"}</span>
            <input
              type="file"
              accept="image/png,image/jpeg,image/webp"
              disabled={offline || busy}
              onChange={(e) => void handleFileSelect(e)}
              className="hidden"
            />
          </label>
        </div>
      </div>

      <form onSubmit={handleUrlCapture} className="flex flex-wrap items-center gap-1.5 text-[11px]">
        <Globe className="h-3.5 w-3.5 text-zinc-500" />
        <input
          type="text"
          disabled={offline || busy}
          value={captureUrl}
          onChange={(e) => setCaptureUrl(e.target.value)}
          placeholder="http://127.0.0.1:5173"
          className="min-w-[180px] flex-1 rounded border border-zinc-300 bg-white px-2 py-1 font-mono text-zinc-800 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-200"
        />
        <button
          type="submit"
          disabled={offline || busy || !captureUrl.trim()}
          className="rounded border border-zinc-300 bg-white px-2.5 py-1 font-medium text-zinc-800 hover:bg-zinc-100 disabled:opacity-40 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-200"
        >
          Capture Headless URL
        </button>
      </form>

      {error && (
        <div className="rounded border border-rose-300 bg-rose-50 px-2.5 py-1.5 text-[11px] text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
          {error}
        </div>
      )}

      {latestBefore && latestAfter && (
        <div className="rounded-lg border border-zinc-200 bg-white p-2.5 dark:border-zinc-800 dark:bg-zinc-950">
          <div className="mb-2 flex items-center justify-between text-[11px] text-zinc-500">
            <span className="inline-flex items-center gap-1 font-medium text-zinc-700 dark:text-zinc-300">
              <ArrowsLeftRight className="h-3.5 w-3.5 text-emerald-500" />
              Interactive Wipe Compare ({latestBefore.label} vs {latestAfter.label})
            </span>
            <input
              type="range"
              min={0}
              max={100}
              value={comparePct}
              onChange={(e) => setComparePct(Number(e.target.value))}
              aria-label="Before and after comparison slider"
              className="w-28 accent-emerald-500"
            />
          </div>
          <div className="relative h-44 w-full overflow-hidden rounded border border-zinc-200 dark:border-zinc-800">
            <AuthScreenshotImg
              imageUrl={latestAfter.image_url}
              alt={`After: ${latestAfter.label}`}
              className="h-full w-full object-contain"
            />
            <div
              className="absolute inset-y-0 left-0 overflow-hidden border-r-2 border-emerald-400"
              style={{ width: `${comparePct}%` }}
            >
              <AuthScreenshotImg
                imageUrl={latestBefore.image_url}
                alt={`Before: ${latestBefore.label}`}
                className="h-full w-full object-contain"
              />
            </div>
          </div>
        </div>
      )}

      {screenshots.length === 0 ? (
        <p className="text-zinc-500">
          No UI screenshots captured yet. Upload Before/After images or capture a dev-server URL.
        </p>
      ) : (
        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
          {screenshots.map((shot) => (
            <div
              key={shot.screenshot_id}
              className="overflow-hidden rounded-lg border border-zinc-200 bg-white dark:border-zinc-800 dark:bg-zinc-950"
            >
              <AuthScreenshotImg
                imageUrl={shot.image_url}
                alt={shot.label}
                className="h-36 w-full object-contain bg-zinc-100 dark:bg-zinc-900"
              />
              <div className="flex items-center justify-between gap-2 border-t border-zinc-200 px-2.5 py-1.5 text-[11px] dark:border-zinc-800">
                <div className="min-w-0">
                  <span
                    className={`mr-1.5 rounded px-1 py-0.5 font-mono text-[9px] uppercase ${
                      shot.phase === "before"
                        ? "bg-amber-500/15 text-amber-700 dark:text-amber-300"
                        : "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                    }`}
                  >
                    {shot.phase}
                  </span>
                  <span className="truncate font-medium text-zinc-800 dark:text-zinc-200">
                    {shot.label}
                  </span>
                </div>
                <span
                  className={`shrink-0 font-mono text-[10px] ${
                    shot.fresh ? "text-emerald-600 dark:text-emerald-400" : "text-amber-600 dark:text-amber-400"
                  }`}
                >
                  {shot.fresh ? "FRESH" : "STALE"} · {shot.viewport}
                </span>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function OwnershipSignoffPanel({
  jobId,
  ownership,
  offline,
  onSignedOff,
}: {
  jobId: string;
  ownership: OwnershipEvaluation | undefined;
  offline: boolean;
  onSignedOff: () => Promise<void> | void;
}) {
  const [ownerHandle, setOwnerHandle] = useState(
    () => ownership?.missing_owners[0] || ownership?.required_owners[0] || "@owner",
  );
  const [note, setNote] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (ownership?.missing_owners[0]) {
      setOwnerHandle(ownership.missing_owners[0]);
    }
  }, [ownership?.missing_owners]);

  async function handleSignoff(e: FormEvent) {
    e.preventDefault();
    if (offline || !ownerHandle.trim()) return;
    setSubmitting(true);
    setError(null);
    try {
      await signoffJobOwnership(jobId, {
        owner_handle: ownerHandle.trim(),
        note: note.trim(),
      });
      setNote("");
      await onSignedOff();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to record owner sign-off");
    } finally {
      setSubmitting(false);
    }
  }

  if (!ownership) {
    return <p className="text-zinc-500">Ownership evaluation loading...</p>;
  }

  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 font-medium text-zinc-800 dark:text-zinc-200">
          <UsersThree className="h-3.5 w-3.5 text-emerald-500 dark:text-emerald-400" />
          <span>Team Ownership &amp; CODEOWNERS Gate</span>
        </div>
        <span
          className={`inline-flex items-center gap-1 rounded px-2 py-0.5 text-[10px] font-medium ${
            ownership.satisfied
              ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
              : "bg-amber-500/15 text-amber-700 dark:text-amber-300"
          }`}
        >
          {ownership.satisfied ? (
            <>
              <CheckCircle className="h-3 w-3" weight="fill" />
              Satisfied
            </>
          ) : (
            <>
              <Warning className="h-3 w-3" weight="fill" />
              Sign-Off Required ({ownership.missing_owners.join(", ")})
            </>
          )}
        </span>
      </div>

      {ownership.matched_files.length === 0 ? (
        <p className="text-zinc-500">
          No changed files matched CODEOWNERS or repository ownership rules.
        </p>
      ) : (
        <div className="space-y-1">
          {ownership.matched_files.map((mf) => (
            <div
              key={mf.path}
              className="flex flex-wrap items-center justify-between gap-2 rounded border border-zinc-200 bg-white px-2.5 py-1 text-[11px] dark:border-zinc-800 dark:bg-zinc-950"
            >
              <span className="font-mono text-zinc-800 dark:text-zinc-200">{mf.path}</span>
              <span className="text-zinc-500">
                {mf.owners.join(", ")} · {mf.source}
                {mf.require_explicit_signoff ? " (gated)" : ""}
              </span>
            </div>
          ))}
        </div>
      )}

      {error && (
        <div className="rounded border border-rose-300 bg-rose-50 px-2.5 py-1 text-[11px] text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
          {error}
        </div>
      )}

      <form onSubmit={handleSignoff} className="flex flex-wrap items-center gap-1.5 text-[11px]">
        <input
          type="text"
          disabled={offline || submitting}
          value={ownerHandle}
          onChange={(e) => setOwnerHandle(e.target.value)}
          placeholder="@owner"
          className="w-32 rounded border border-zinc-300 bg-white px-2 py-1 font-mono text-zinc-900 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-100"
        />
        <input
          type="text"
          disabled={offline || submitting}
          value={note}
          onChange={(e) => setNote(e.target.value)}
          placeholder="Approval note (optional)"
          className="min-w-[140px] flex-1 rounded border border-zinc-300 bg-white px-2 py-1 text-zinc-900 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-100"
        />
        <button
          type="submit"
          disabled={offline || submitting || !ownerHandle.trim()}
          className="inline-flex items-center gap-1 rounded bg-emerald-500 px-2.5 py-1 font-medium text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
        >
          <ShieldCheck className="h-3 w-3" />
          {submitting ? "Signing..." : "Owner Sign-Off"}
        </button>
      </form>
    </div>
  );
}

export function ProjectPolicyToggleBar({
  projectSlug,
  offline,
}: {
  projectSlug: string;
  offline: boolean;
}) {
  const [policy, setPolicy] = useState<ProjectPolicy | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let active = true;
    void fetchProjectPolicy(projectSlug)
      .then((res) => {
        if (active) setPolicy(res);
      })
      .catch(() => {
        if (active) setPolicy(null);
      });
    return () => {
      active = false;
    };
  }, [projectSlug]);

  if (!policy) return null;

  async function toggleField(
    patch: Partial<{ auto_fallback: boolean; require_codeowners_signoff: boolean }>,
  ) {
    if (offline || saving) return;
    setSaving(true);
    try {
      const updated = await updateProjectPolicy(projectSlug, patch);
      setPolicy(updated);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-3 border-b border-zinc-200 bg-zinc-50/80 px-4 py-1.5 text-[11px] dark:border-zinc-800/70 dark:bg-zinc-900/30">
      <label className="inline-flex cursor-pointer items-center gap-1.5 text-zinc-700 dark:text-zinc-300">
        <input
          type="checkbox"
          disabled={offline || saving}
          checked={policy.auto_fallback}
          onChange={(e) => void toggleField({ auto_fallback: e.target.checked })}
          className="rounded border-zinc-300 text-emerald-500 focus:ring-0 dark:border-zinc-700"
        />
        <span>Opt-in Auto Free-First Fallback</span>
      </label>

      <label className="inline-flex cursor-pointer items-center gap-1.5 text-zinc-700 dark:text-zinc-300">
        <input
          type="checkbox"
          disabled={offline || saving}
          checked={policy.require_codeowners_signoff}
          onChange={(e) =>
            void toggleField({ require_codeowners_signoff: e.target.checked })
          }
          className="rounded border-zinc-300 text-emerald-500 focus:ring-0 dark:border-zinc-700"
        />
        <span>Require CODEOWNERS Sign-Off on Merge</span>
      </label>

      <span className="ml-auto font-mono text-[10px] text-zinc-500">
        profile: {policy.policy_profile} · free_first: {String(policy.free_first)}
      </span>
    </div>
  );
}
