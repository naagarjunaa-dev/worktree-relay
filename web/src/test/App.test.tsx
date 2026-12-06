import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import type {
  ChatMessageRecord,
  ChatThreadSummary,
  JobRecord,
  ProjectSummary,
  WorkflowCollection,
} from "../types";

function makeSampleWorkflows(): WorkflowCollection {
  return {
    version: 1,
    default_workflow: "feature",
    workflows: {
      feature: {
        workflow_id: "feature",
        name: "Feature Workflow",
        description: "Plan, approve, implement, verify",
        nodes: [
          {
            id: "start",
            type: "start",
            label: "Start",
            position: { x: 40, y: 120 },
            config: {},
          },
          {
            id: "plan",
            type: "task",
            label: "Plan",
            position: { x: 220, y: 120 },
            config: {
              stage: "PLANNING",
              runtime: "codex",
              model: "gpt-5-codex",
              access: "read_only",
            },
          },
          {
            id: "approve",
            type: "approval",
            label: "Human Approval",
            position: { x: 400, y: 120 },
            config: { gate: "plan_approval" },
          },
          {
            id: "end",
            type: "end",
            label: "Ready",
            position: { x: 580, y: 120 },
            config: {},
          },
        ],
        edges: [
          { id: "e1", source: "start", target: "plan", condition: "always", label: "" },
          { id: "e2", source: "plan", target: "approve", condition: "always", label: "" },
          { id: "e3", source: "approve", target: "end", condition: "always", label: "" },
        ],
      },
      bugfix: {
        workflow_id: "bugfix",
        name: "Bugfix Workflow",
        description: "Fast implement and test",
        nodes: [
          {
            id: "start",
            type: "start",
            label: "Start",
            position: { x: 40, y: 120 },
            config: {},
          },
          {
            id: "fix",
            type: "task",
            label: "Fix Bug",
            position: { x: 240, y: 120 },
            config: { stage: "IMPLEMENTING", runtime: "claude", model: "claude-sonnet-4-6" },
          },
          {
            id: "end",
            type: "end",
            label: "Done",
            position: { x: 440, y: 120 },
            config: {},
          },
        ],
        edges: [
          { id: "eb1", source: "start", target: "fix", condition: "always", label: "" },
          { id: "eb2", source: "fix", target: "end", condition: "always", label: "" },
        ],
      },
    },
  };
}

describe("Worktree Relay Workspace PWA", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it("scans projects, switches to Workflow Studio, sends chat with bugfix suggestion, and approves plan", async () => {
    const workflows = makeSampleWorkflows();
    const project: ProjectSummary = {
      slug: "demo-api",
      name: "demo-api",
      path: "/mnt/Data/projects/demo-api",
      is_git_repo: true,
      current_branch: "main",
      detected_stack: ["python", "fastapi"],
      has_relay_config: true,
      has_workflows: true,
      policy_profile: "standard",
      workflow_names: ["feature", "bugfix"],
      active_thread_count: 1,
    };

    let thread: ChatThreadSummary = {
      thread_id: "thr_1",
      project_path: project.path,
      job_id: "job_1",
      title: "Fix webhook crash",
      workflow_name: "feature",
      preferred_runtime: "codex",
      preferred_model: "gpt-5-codex",
      preferred_account: null,
      active_node_id: "plan",
      created_at: "2026-12-06T00:00:00Z",
      job_status: "AWAITING_PLAN_APPROVAL",
      state_version: 2,
      plan_approved: false,
    };

    let job: JobRecord = {
      job_id: "job_1",
      repo_path: project.path,
      base_commit: "abc1234",
      worktree_path: "/mnt/Data/worktree-relay/worktrees/job_1",
      policy_profile: "standard",
      status: "AWAITING_PLAN_APPROVAL",
      active_plan_revision_id: "rev_1",
      locked_by_attempt_id: null,
      state_version: 2,
      created_at: "2026-12-06T00:00:00Z",
      plan_approved: false,
    };

    const messages: ChatMessageRecord[] = [
      {
        message_id: "msg_1",
        thread_id: "thr_1",
        role: "assistant",
        content_md: "Plan prepared for endpoint fix.",
        attempt_id: "att_1",
        matched_skills: [{ name: "python", sha256: "abcdef1234567890" }],
        snapshot_sha: "deadbeef1234",
        node_id: "plan",
        created_at: "2026-12-06T00:01:00Z",
      },
    ];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";

      if (url === "/api/projects" && method === "GET") {
        return new Response(
          JSON.stringify({ projects_dir: "/mnt/Data/projects", projects: [project] }),
          { status: 200 },
        );
      }
      if (url === "/api/projects/demo-api/threads" && method === "GET") {
        return new Response(JSON.stringify({ threads: [thread] }), { status: 200 });
      }
      if (url === "/api/projects/demo-api/workflows" && method === "GET") {
        return new Response(JSON.stringify(workflows), { status: 200 });
      }
      if (url.startsWith("/api/providers")) {
        return new Response(
          JSON.stringify({
            policy_profile: "standard",
            allowed_accounts: [],
            free_first: true,
            metered_allowance_usd: 0,
            providers: [
              {
                runtime_id: "codex",
                models: [
                  {
                    runtime_id: "codex",
                    model_id: "gpt-5-codex",
                    display_name: "Codex GPT-5",
                    can_edit_files: true,
                    can_run_shell: true,
                    can_read_only: true,
                    enabled: true,
                    disabled_reason: null,
                  },
                ],
              },
            ],
          }),
          { status: 200 },
        );
      }
      if (url === "/api/threads/thr_1" && method === "GET") {
        return new Response(
          JSON.stringify({
            thread,
            job,
            active_plan_revision: {
              revision_id: "rev_1",
              job_id: "job_1",
              version_num: 1,
              content_md: "1. Patch webhook parser",
              approved_by_device_id: job.plan_approved ? "local-desktop" : null,
              approved_at: job.plan_approved ? "2026-12-06T00:02:00Z" : null,
              created_at: "2026-12-06T00:00:00Z",
            },
            messages,
            attempts: [],
            check_results: [],
            workflows,
            current_snapshot_sha: "deadbeef1234",
          }),
          { status: 200 },
        );
      }
      if (url === "/api/threads/thr_1/messages" && method === "POST") {
        const headers = init?.headers as Headers;
        expect(headers.get("Idempotency-Key")).toBeTruthy();
        messages.push({
          message_id: "msg_2",
          thread_id: "thr_1",
          role: "user",
          content_md: "Fix urgent crash bug in webhook",
          attempt_id: null,
          matched_skills: [],
          snapshot_sha: null,
          node_id: null,
          created_at: "2026-12-06T00:01:30Z",
        });
        return new Response(
          JSON.stringify({
            thread,
            job,
            messages: [messages[1]],
            suggest_bugfix_workflow: true,
          }),
          { status: 200 },
        );
      }
      if (url === "/api/threads/thr_1" && method === "PATCH") {
        const body = JSON.parse(String(init?.body)) as { workflow_name?: string };
        thread = { ...thread, workflow_name: body.workflow_name ?? null };
        return new Response(JSON.stringify({ thread }), { status: 200 });
      }
      if (url === "/api/threads/thr_1/continue" && method === "POST") {
        const headers = init?.headers as Headers;
        expect(headers.get("Idempotency-Key")).toBeTruthy();
        job = { ...job, status: "READY_FOR_PR", state_version: 3, plan_approved: true };
        thread = {
          ...thread,
          active_node_id: "end",
          job_status: "READY_FOR_PR",
          plan_approved: true,
        };
        return new Response(JSON.stringify({ thread, job, messages: [] }), { status: 200 });
      }

      return new Response("Not found", { status: 404 });
    });

    vi.stubGlobal("fetch", fetchMock);

    render(<App />);

    // Project & thread & matched skill chip appear
    expect((await screen.findAllByText("demo-api")).length).toBeGreaterThan(0);
    expect(await screen.findByText("Plan prepared for endpoint fix.")).toBeInTheDocument();
    expect(screen.getByTitle("SHA-256: abcdef1234567890")).toHaveTextContent("python");

    // Open BPMN Workflow Studio tab and inspect rendered nodes
    fireEvent.click(screen.getByRole("button", { name: /Workflow Studio/i }));
    expect(await screen.findByRole("button", { name: /Bugfix Workflow/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Check Gate/i })).toBeInTheDocument();
    expect(await screen.findByText("Human Approval")).toBeInTheDocument();

    // Toggle Light & Dark mode
    const themeToggle = screen.getByRole("button", { name: /Switch to light mode/i });
    fireEvent.click(themeToggle);
    expect(document.documentElement.classList.contains("dark")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: /Switch to dark mode/i }));
    expect(document.documentElement.classList.contains("dark")).toBe(true);

    // Return to Chat tab
    fireEvent.click(screen.getAllByRole("button", { name: /^Chat$/i })[0]);

    // Send a bugfix message -> see smart Bugfix suggestion banner -> approve plan
    const textarea = await screen.findByPlaceholderText(/Describe what to build or fix/i);
    fireEvent.change(textarea, { target: { value: "Fix urgent crash bug in webhook" } });
    fireEvent.click(screen.getByRole("button", { name: /Send message/i }));

    expect(
      await screen.findByRole("button", { name: /Use Bugfix Workflow/i }),
    ).toBeInTheDocument();

    const approveBtn = await screen.findByRole("button", {
      name: /Approve & Continue/i,
    });
    fireEvent.click(approveBtn);

    await waitFor(() => {
      expect(screen.getAllByText(/Ready to Merge/i).length).toBeGreaterThan(0);
    });
  });

  it("creates a new project via modal and handles offline cache mode cleanly", async () => {
    const workflows = makeSampleWorkflows();
    const createdProject: ProjectSummary = {
      slug: "new-service",
      name: "new-service",
      path: "/mnt/Data/projects/new-service",
      is_git_repo: true,
      current_branch: "main",
      detected_stack: [],
      has_relay_config: true,
      has_workflows: true,
      policy_profile: "standard",
      workflow_names: ["feature", "bugfix"],
      active_thread_count: 0,
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";
      if (url === "/api/projects" && method === "GET") {
        return new Response(
          JSON.stringify({ projects_dir: "/mnt/Data/projects", projects: [] }),
          { status: 200 },
        );
      }
      if (url === "/api/projects" && method === "POST") {
        return new Response(
          JSON.stringify({ project: createdProject, workflows }),
          { status: 201 },
        );
      }
      if (url === "/api/projects/new-service/threads") {
        return new Response(JSON.stringify({ threads: [] }), { status: 200 });
      }
      if (url === "/api/projects/new-service/workflows") {
        return new Response(JSON.stringify(workflows), { status: 200 });
      }
      if (url.startsWith("/api/providers")) {
        return new Response(
          JSON.stringify({
            policy_profile: "standard",
            allowed_accounts: [],
            free_first: true,
            metered_allowance_usd: 0,
            providers: [],
          }),
          { status: 200 },
        );
      }
      return new Response("Not found", { status: 404 });
    });

    vi.stubGlobal("fetch", fetchMock);
    const { unmount } = render(<App />);

    const newBtn = await screen.findByRole("button", { name: /Create First Project/i });
    fireEvent.click(newBtn);

    const nameInput = await screen.findByPlaceholderText("billing-service");
    fireEvent.change(nameInput, { target: { value: "new-service" } });
    fireEvent.click(screen.getByRole("button", { name: /^Create Project$/i }));

    expect(await screen.findByText("Workspace Ready: new-service")).toBeInTheDocument();
    unmount();

    // Now simulate offline read-only cache with stored projects
    localStorage.setItem(
      "worktree_relay_cached_projects",
      JSON.stringify({
        projects_dir: "/mnt/Data/projects",
        projects: [createdProject],
      }),
    );
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("Network down")));

    render(<App />);
    expect(await screen.findByText(/Offline Cache/i)).toBeInTheDocument();
    expect(screen.getAllByText("new-service").length).toBeGreaterThan(0);
  });
});
