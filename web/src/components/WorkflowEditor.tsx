import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesInitialized,
  useNodesState,
  useReactFlow,
  type Connection,
  type Edge,
  type Node,
  type NodeProps,
  type NodeTypes,
} from "@xyflow/react";
import {
  CheckCircle,
  Cpu,
  Flag,
  FloppyDisk,
  GitBranch,
  Lock,
  Play,
  Plus,
  ShieldCheck,
  TerminalWindow,
  Trash,
} from "@phosphor-icons/react";
import { ProjectPolicyToggleBar } from "./Phase3Panels";
import type {
  ProjectSummary,
  ProviderEntry,
  WorkflowCollection,
  WorkflowDefinition,
  WorkflowEdgeDef,
  WorkflowNodeDef,
  WorkflowNodeType,
} from "../types";

interface BpmnNodeData extends Record<string, unknown> {
  nodeDef: WorkflowNodeDef;
}

type BpmnNode = Node<BpmnNodeData>;

function NodeIcon({ type }: { type: WorkflowNodeType }) {
  switch (type) {
    case "start":
      return <Play className="h-3.5 w-3.5 text-emerald-500 dark:text-emerald-400" weight="fill" />;
    case "task":
      return <Cpu className="h-3.5 w-3.5 text-sky-600 dark:text-sky-400" weight="duotone" />;
    case "approval":
      return <Lock className="h-3.5 w-3.5 text-amber-600 dark:text-amber-400" weight="duotone" />;
    case "check":
      return <TerminalWindow className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" weight="duotone" />;
    case "end":
      return <Flag className="h-3.5 w-3.5 text-zinc-600 dark:text-zinc-300" weight="duotone" />;
  }
}

function BpmnCardNode({ data, selected }: NodeProps<BpmnNode>) {
  const def = data.nodeDef;
  const runtime = typeof def.config.runtime === "string" ? def.config.runtime : "";
  const model = typeof def.config.model === "string" ? def.config.model : "";
  const stage = typeof def.config.stage === "string" ? def.config.stage : "";
  const access = typeof def.config.access === "string" ? def.config.access : "";
  const maxRetries =
    typeof def.config.max_retries === "number" ? def.config.max_retries : null;

  const isStart = def.type === "start";
  const isEnd = def.type === "end";
  const isCheck = def.type === "check";

  const ringClass = selected
    ? "border-emerald-500 ring-2 ring-emerald-500/30"
    : def.type === "approval"
      ? "border-amber-400/60 hover:border-amber-500 dark:border-amber-500/35 dark:hover:border-amber-400/60"
      : def.type === "check"
        ? "border-emerald-400/60 hover:border-emerald-500 dark:border-emerald-500/30 dark:hover:border-emerald-500/60"
        : "border-zinc-300 hover:border-zinc-400 dark:border-zinc-700/90 dark:hover:border-zinc-600";

  return (
    <div
      className={`min-w-[172px] max-w-[220px] rounded-lg border bg-white px-3 py-2 text-left shadow-sm transition-colors dark:bg-zinc-900/95 dark:shadow-md ${ringClass}`}
    >
      {!isStart && (
        <Handle
          type="target"
          position={Position.Left}
          className="!h-2.5 !w-2.5 !border-white !bg-zinc-500 dark:!border-zinc-950 dark:!bg-zinc-400"
        />
      )}

      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <NodeIcon type={def.type} />
          <span className="text-[10px] font-medium uppercase tracking-wider text-zinc-500">
            {def.type}
          </span>
        </div>
        {stage && (
          <span className="rounded bg-zinc-100 px-1.5 py-0.5 font-mono text-[9px] text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400">
            {stage}
          </span>
        )}
      </div>

      <div className="mt-1 truncate text-xs font-medium text-zinc-900 dark:text-zinc-100">
        {def.label}
      </div>

      {def.type === "task" && (
        <div className="mt-1.5 flex flex-wrap items-center gap-1">
          <span className="truncate rounded border border-zinc-200 bg-zinc-50 px-1.5 py-0.5 font-mono text-[10px] text-zinc-700 dark:border-zinc-800 dark:bg-zinc-950/70 dark:text-zinc-300">
            {runtime || "free-first"}
            {model ? ` · ${model}` : ""}
          </span>
          {access && (
            <span className="rounded bg-zinc-100 px-1 py-0.5 text-[9px] text-zinc-600 dark:bg-zinc-800/80 dark:text-zinc-400">
              {access}
            </span>
          )}
        </div>
      )}

      {def.type === "check" && (
        <div className="mt-1.5 flex items-center justify-between text-[10px] text-zinc-600 dark:text-zinc-400">
          <span>Checks gate</span>
          {maxRetries !== null && (
            <span className="font-mono text-zinc-500">retry ≤{maxRetries}</span>
          )}
        </div>
      )}

      {def.type === "approval" && (
        <div className="mt-1 text-[10px] text-amber-700 dark:text-amber-300/80">
          Human sign-off required
        </div>
      )}

      {!isEnd && !isCheck && (
        <Handle
          type="source"
          position={Position.Right}
          className="!h-2.5 !w-2.5 !border-white !bg-emerald-500 dark:!border-zinc-950 dark:!bg-emerald-400"
        />
      )}

      {isCheck && (
        <>
          <Handle
            id="on_pass"
            type="source"
            position={Position.Right}
            style={{ top: "34%" }}
            className="!h-2.5 !w-2.5 !border-white !bg-emerald-500 dark:!border-zinc-950 dark:!bg-emerald-400"
          />
          <Handle
            id="on_fail"
            type="source"
            position={Position.Right}
            style={{ top: "70%" }}
            className="!h-2.5 !w-2.5 !border-white !bg-rose-500 dark:!border-zinc-950 dark:!bg-rose-400"
          />
        </>
      )}
    </div>
  );
}

const NODE_TYPES: NodeTypes = {
  start: BpmnCardNode,
  task: BpmnCardNode,
  approval: BpmnCardNode,
  check: BpmnCardNode,
  end: BpmnCardNode,
};

function toReactFlowEdges(wf: WorkflowDefinition, theme: "dark" | "light"): Edge[] {
  return wf.edges.map((edge) => {
    const isFail = edge.condition === "on_fail";
    const isPass = edge.condition === "on_pass";
    const defaultStroke = theme === "dark" ? "#71717a" : "#71717a";
    const stroke = isFail ? "#fb7185" : isPass ? "#10b981" : defaultStroke;
    return {
      id: edge.id,
      source: edge.source,
      target: edge.target,
      sourceHandle: isFail ? "on_fail" : isPass ? "on_pass" : undefined,
      label: edge.label || (edge.condition !== "always" ? edge.condition : ""),
      animated: edge.condition === "on_fail",
      style: { stroke, strokeWidth: 1.75 },
      labelStyle: {
        fill: theme === "dark" ? "#d4d4d8" : "#3f3f46",
        fontSize: 10,
      },
      labelBgStyle: {
        fill: theme === "dark" ? "#09090b" : "#fafafa",
        fillOpacity: 0.9,
      },
      markerEnd: { type: MarkerType.ArrowClosed, color: stroke },
    };
  });
}

function CanvasFitController({ triggerKey }: { triggerKey: string }) {
  const { fitView } = useReactFlow();
  const nodesInitialized = useNodesInitialized();
  const lastFittedRef = useRef<string>("");

  useEffect(() => {
    if (!nodesInitialized) return;
    if (lastFittedRef.current === triggerKey) return;
    lastFittedRef.current = triggerKey;
    const raf = requestAnimationFrame(() => {
      void fitView({ padding: 0.22, maxZoom: 1.05, duration: 150 });
    });
    return () => cancelAnimationFrame(raf);
  }, [nodesInitialized, triggerKey, fitView]);

  return null;
}

export function WorkflowProgressBar({
  workflow,
  activeNodeId,
  compact = false,
  onEditWorkflow,
}: {
  workflow: WorkflowDefinition | null;
  activeNodeId: string | null;
  compact?: boolean;
  onEditWorkflow?: () => void;
}) {
  if (!workflow) {
    return (
      <div className="flex items-center justify-between gap-2 rounded-lg border border-zinc-200 bg-zinc-50 px-3 py-1.5 text-xs text-zinc-600 dark:border-zinc-800/80 dark:bg-zinc-900/50 dark:text-zinc-400">
        <div className="flex items-center gap-2">
          <GitBranch className="h-3.5 w-3.5 text-zinc-500" />
          <span>Direct Mode (No BPMN Workflow · Isolated Worktree)</span>
        </div>
        {onEditWorkflow && (
          <button
            type="button"
            onClick={onEditWorkflow}
            className="text-[11px] font-medium text-zinc-700 underline-offset-2 hover:text-emerald-600 hover:underline dark:text-zinc-300 dark:hover:text-emerald-400"
          >
            Configure Workflows
          </button>
        )}
      </div>
    );
  }

  const orderedNodes = [...workflow.nodes].sort(
    (a, b) => (a.position?.x ?? 0) - (b.position?.x ?? 0),
  );
  const activeIndex = activeNodeId
    ? orderedNodes.findIndex((n) => n.id === activeNodeId)
    : -1;

  return (
    <div className="flex items-center justify-between gap-3 overflow-x-auto rounded-lg border border-zinc-200 bg-zinc-50 px-3 py-1.5 dark:border-zinc-800/80 dark:bg-zinc-900/50">
      <div className="flex items-center gap-1.5">
        <span className="shrink-0 font-mono text-[10px] uppercase tracking-wider text-zinc-500">
          {workflow.name}
        </span>
        <span className="text-zinc-300 dark:text-zinc-700">/</span>
        {orderedNodes.map((node, idx) => {
          const isCurrent = node.id === activeNodeId;
          const isPassed = activeIndex > idx;
          return (
            <div key={node.id} className="flex shrink-0 items-center gap-1">
              <span
                className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] transition-colors ${
                  isCurrent
                    ? "border border-emerald-500/40 bg-emerald-500/15 font-medium text-emerald-700 dark:text-emerald-300"
                    : isPassed
                      ? "bg-zinc-200/80 text-zinc-800 dark:bg-zinc-800/70 dark:text-zinc-300"
                      : "text-zinc-500"
                }`}
              >
                {isPassed ? (
                  <CheckCircle
                    className="h-3 w-3 text-emerald-600 dark:text-emerald-400"
                    weight="fill"
                  />
                ) : (
                  <NodeIcon type={node.type} />
                )}
                {!compact || isCurrent || node.type !== "start" ? (
                  <span>{node.label}</span>
                ) : null}
              </span>
              {idx < orderedNodes.length - 1 && (
                <span className="text-[10px] text-zinc-400 dark:text-zinc-700">→</span>
              )}
            </div>
          );
        })}
      </div>
      {onEditWorkflow && (
        <button
          type="button"
          onClick={onEditWorkflow}
          className="shrink-0 text-[11px] font-medium text-zinc-600 hover:text-emerald-600 dark:text-zinc-400 dark:hover:text-emerald-400"
        >
          Edit Graph
        </button>
      )}
    </div>
  );
}

export function WorkflowEditor({
  project,
  workflows,
  providers,
  offline,
  theme = "dark",
  onSave,
  onUseWorkflowInChat,
}: {
  project: ProjectSummary;
  workflows: WorkflowCollection;
  providers: ProviderEntry[];
  offline: boolean;
  theme?: "dark" | "light";
  onSave: (updated: WorkflowCollection) => Promise<void>;
  onUseWorkflowInChat?: (workflowKey: string) => void;
}) {
  const [draft, setDraft] = useState<WorkflowCollection>(workflows);
  const workflowKeys = useMemo(() => Object.keys(draft.workflows), [draft]);
  const [activeKey, setActiveKey] = useState<string>(
    workflows.default_workflow || workflowKeys[0] || "feature",
  );
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);
  const [newWorkflowName, setNewWorkflowName] = useState("");
  const [showNewWfInput, setShowNewWfInput] = useState(false);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [layoutVersion, setLayoutVersion] = useState(0);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [rfNodes, setRfNodes, onNodesChange] = useNodesState<BpmnNode>([]);
  const [rfEdges, setRfEdges, onEdgesChange] = useEdgesState<Edge>([]);

  useEffect(() => {
    setDraft(workflows);
    const keys = Object.keys(workflows.workflows);
    setActiveKey((prev) =>
      workflows.workflows[prev]
        ? prev
        : workflows.default_workflow || keys[0] || "feature",
    );
    setSelectedNodeId(null);
    setSelectedEdgeId(null);
    setDirty(false);
    setLayoutVersion((v) => v + 1);
  }, [workflows, project.slug]);

  const activeWorkflow = draft.workflows[activeKey] ?? null;

  // Populate React Flow state whenever the active workflow tab or project changes,
  // or when nodes/edges are added/edited/removed, preserving measured dimensions!
  useEffect(() => {
    if (!activeWorkflow) {
      setRfNodes([]);
      setRfEdges([]);
      return;
    }
    setRfNodes((prevNodes) => {
      const prevById = new Map(prevNodes.map((n) => [n.id, n]));
      return activeWorkflow.nodes.map((node, idx) => {
        const prev = prevById.get(node.id);
        return {
          id: node.id,
          type: node.type,
          position: node.position ?? prev?.position ?? { x: 40 + idx * 210, y: 120 },
          data: { nodeDef: node },
          measured: prev?.measured,
          selected: node.id === selectedNodeId,
        };
      });
    });
    setRfEdges(toReactFlowEdges(activeWorkflow, theme));
  }, [activeWorkflow, activeKey, selectedNodeId, theme, setRfNodes, setRfEdges]);

  const selectedNode = useMemo(
    () => activeWorkflow?.nodes.find((n) => n.id === selectedNodeId) ?? null,
    [activeWorkflow, selectedNodeId],
  );
  const selectedEdge = useMemo(
    () => activeWorkflow?.edges.find((e) => e.id === selectedEdgeId) ?? null,
    [activeWorkflow, selectedEdgeId],
  );

  const mutateActiveWorkflow = useCallback(
    (updater: (wf: WorkflowDefinition) => WorkflowDefinition) => {
      setDraft((prev) => {
        const current = prev.workflows[activeKey];
        if (!current) return prev;
        return {
          ...prev,
          workflows: {
            ...prev.workflows,
            [activeKey]: updater(current),
          },
        };
      });
      setDirty(true);
      setStatusMessage(null);
    },
    [activeKey],
  );

  const handleNodeDragStop = useCallback(
    (_event: unknown, draggedNode: BpmnNode) => {
      mutateActiveWorkflow((wf) => ({
        ...wf,
        nodes: wf.nodes.map((n) =>
          n.id === draggedNode.id
            ? { ...n, position: draggedNode.position }
            : n,
        ),
      }));
    },
    [mutateActiveWorkflow],
  );

  const handleConnect = useCallback(
    (connection: Connection) => {
      if (!connection.source || !connection.target) return;
      const cond: WorkflowEdgeDef["condition"] =
        connection.sourceHandle === "on_fail"
          ? "on_fail"
          : connection.sourceHandle === "on_pass"
            ? "on_pass"
            : "always";
      const newEdge: WorkflowEdgeDef = {
        id: `edge_${Date.now().toString(36)}`,
        source: connection.source,
        target: connection.target,
        condition: cond,
        label: cond === "always" ? "" : cond === "on_pass" ? "pass" : "fail",
      };
      mutateActiveWorkflow((wf) => ({
        ...wf,
        edges: [...wf.edges, newEdge],
      }));
    },
    [mutateActiveWorkflow],
  );

  function addNode(type: WorkflowNodeType) {
    if (!activeWorkflow) return;
    const count = activeWorkflow.nodes.length;
    const id = `${type}_${Date.now().toString(36)}`;
    const baseConfig: Record<string, unknown> =
      type === "task"
        ? {
            stage: "IMPLEMENTING",
            runtime: "",
            model: "",
            account: "",
            access: "edit",
            prompt_template: "",
          }
        : type === "check"
          ? { commands: [], max_retries: 2 }
          : type === "approval"
            ? { gate: "plan_approval" }
            : {};

    const newNode: WorkflowNodeDef = {
      id,
      type,
      label:
        type === "task"
          ? "Agent Step"
          : type === "approval"
            ? "Human Approval"
            : type === "check"
              ? "Run Checks"
              : type === "end"
                ? "Done"
                : "Start",
      position: { x: 60 + count * 210, y: 140 },
      config: baseConfig,
    };

    mutateActiveWorkflow((wf) => ({
      ...wf,
      nodes: [...wf.nodes, newNode],
    }));
    setSelectedNodeId(id);
    setSelectedEdgeId(null);
    setLayoutVersion((v) => v + 1);
  }

  function autoLayoutActiveWorkflow() {
    mutateActiveWorkflow((wf) => ({
      ...wf,
      nodes: wf.nodes.map((n, idx) => ({
        ...n,
        position: { x: 40 + idx * 220, y: idx % 2 === 0 ? 120 : 140 },
      })),
    }));
    setLayoutVersion((v) => v + 1);
  }

  function createCustomWorkflow() {
    const slug = newWorkflowName
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9_-]+/g, "_");
    if (!slug) return;
    if (draft.workflows[slug]) {
      setActiveKey(slug);
      setShowNewWfInput(false);
      setNewWorkflowName("");
      setLayoutVersion((v) => v + 1);
      return;
    }
    const startId = "start";
    const taskId = "implement";
    const endId = "end";
    const newWf: WorkflowDefinition = {
      workflow_id: slug,
      name: newWorkflowName.trim(),
      description: "Custom BPMN workflow",
      nodes: [
        {
          id: startId,
          type: "start",
          label: "Start",
          position: { x: 40, y: 120 },
          config: {},
        },
        {
          id: taskId,
          type: "task",
          label: "Execute Task",
          position: { x: 260, y: 120 },
          config: {
            stage: "IMPLEMENTING",
            runtime: "",
            model: "",
            account: "",
            access: "edit",
          },
        },
        {
          id: endId,
          type: "end",
          label: "Complete",
          position: { x: 500, y: 120 },
          config: {},
        },
      ],
      edges: [
        { id: "e1", source: startId, target: taskId, condition: "always", label: "" },
        { id: "e2", source: taskId, target: endId, condition: "always", label: "" },
      ],
    };
    setDraft((prev) => ({
      ...prev,
      workflows: { ...prev.workflows, [slug]: newWf },
    }));
    setActiveKey(slug);
    setDirty(true);
    setShowNewWfInput(false);
    setNewWorkflowName("");
    setLayoutVersion((v) => v + 1);
  }

  function updateNodeField(
    nodeId: string,
    patch: Partial<WorkflowNodeDef>,
    configPatch?: Record<string, unknown>,
  ) {
    mutateActiveWorkflow((wf) => ({
      ...wf,
      nodes: wf.nodes.map((n) =>
        n.id === nodeId
          ? {
              ...n,
              ...patch,
              config: configPatch ? { ...n.config, ...configPatch } : n.config,
            }
          : n,
      ),
    }));
  }

  function deleteNode(nodeId: string) {
    mutateActiveWorkflow((wf) => ({
      ...wf,
      nodes: wf.nodes.filter((n) => n.id !== nodeId),
      edges: wf.edges.filter((e) => e.source !== nodeId && e.target !== nodeId),
    }));
    if (selectedNodeId === nodeId) setSelectedNodeId(null);
  }

  function updateEdgeField(edgeId: string, patch: Partial<WorkflowEdgeDef>) {
    mutateActiveWorkflow((wf) => ({
      ...wf,
      edges: wf.edges.map((e) => (e.id === edgeId ? { ...e, ...patch } : e)),
    }));
  }

  function deleteEdge(edgeId: string) {
    mutateActiveWorkflow((wf) => ({
      ...wf,
      edges: wf.edges.filter((e) => e.id !== edgeId),
    }));
    if (selectedEdgeId === edgeId) setSelectedEdgeId(null);
  }

  async function handleSave() {
    setSaving(true);
    setError(null);
    setStatusMessage(null);
    try {
      await onSave(draft);
      setDirty(false);
      setStatusMessage("Workflows saved to .worktree-relay/workflows.json");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  const selectedRuntime =
    selectedNode && typeof selectedNode.config.runtime === "string"
      ? selectedNode.config.runtime
      : "";
  const availableModelsForRuntime = useMemo(() => {
    if (!selectedRuntime) return [];
    const provider = providers.find((p) => p.runtime_id === selectedRuntime);
    return provider?.models ?? [];
  }, [providers, selectedRuntime]);

  if (!activeWorkflow) {
    return (
      <div className="p-6 text-sm text-zinc-500 dark:text-zinc-400">
        No workflows defined for {project.name}.
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col bg-zinc-50 dark:bg-zinc-950">
      {/* Workflow Tabs + Actions */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-200 bg-white px-4 py-2.5 dark:border-zinc-800/80 dark:bg-zinc-950">
        <div className="flex flex-wrap items-center gap-1.5">
          {workflowKeys.map((key) => {
            const wf = draft.workflows[key];
            const isActive = key === activeKey;
            const isDefault = draft.default_workflow === key;
            return (
              <button
                key={key}
                type="button"
                onClick={() => {
                  setActiveKey(key);
                  setSelectedNodeId(null);
                  setSelectedEdgeId(null);
                  setLayoutVersion((v) => v + 1);
                }}
                className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors ${
                  isActive
                    ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                    : "border-zinc-200 bg-zinc-50 text-zinc-600 hover:border-zinc-300 hover:text-zinc-900 dark:border-zinc-800 dark:bg-zinc-900/50 dark:text-zinc-400 dark:hover:border-zinc-700 dark:hover:text-zinc-200"
                }`}
              >
                <span>{wf.name || key}</span>
                {isDefault && (
                  <span className="rounded bg-zinc-200 px-1 py-0.2 text-[9px] text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400">
                    default
                  </span>
                )}
              </button>
            );
          })}

          {showNewWfInput ? (
            <div className="flex items-center gap-1">
              <input
                type="text"
                placeholder="hotfix"
                value={newWorkflowName}
                onChange={(e) => setNewWorkflowName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") createCustomWorkflow();
                }}
                className="w-28 rounded-md border border-zinc-300 bg-white px-2 py-1 text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100"
              />
              <button
                type="button"
                onClick={createCustomWorkflow}
                className="rounded-md bg-zinc-900 px-2 py-1 text-xs text-white hover:bg-zinc-800 dark:bg-zinc-800 dark:text-zinc-200 dark:hover:bg-zinc-700"
              >
                Add
              </button>
            </div>
          ) : (
            <button
              type="button"
              disabled={offline}
              onClick={() => setShowNewWfInput(true)}
              className="inline-flex items-center gap-1 rounded-lg border border-dashed border-zinc-300 px-2.5 py-1 text-xs text-zinc-600 hover:border-zinc-400 hover:text-zinc-900 disabled:opacity-40 dark:border-zinc-800 dark:text-zinc-400 dark:hover:border-zinc-700 dark:hover:text-zinc-200"
            >
              <Plus className="h-3.5 w-3.5" />
              New Workflow
            </button>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {draft.default_workflow !== activeKey && (
            <button
              type="button"
              disabled={offline}
              onClick={() => {
                setDraft((prev) => ({ ...prev, default_workflow: activeKey }));
                setDirty(true);
              }}
              className="rounded-lg border border-zinc-200 px-2.5 py-1 text-xs text-zinc-700 hover:bg-zinc-100 disabled:opacity-40 dark:border-zinc-800 dark:text-zinc-300 dark:hover:bg-zinc-900"
            >
              Set Default
            </button>
          )}
          {onUseWorkflowInChat && (
            <button
              type="button"
              onClick={() => onUseWorkflowInChat(activeKey)}
              className="rounded-lg border border-zinc-200 bg-zinc-50 px-2.5 py-1 text-xs text-zinc-800 hover:border-zinc-300 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:border-zinc-700"
            >
              Use in Chat
            </button>
          )}
          <button
            type="button"
            disabled={offline || saving || !dirty}
            onClick={handleSave}
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3 py-1 text-xs font-medium text-zinc-950 transition-colors hover:bg-emerald-400 disabled:opacity-40"
          >
            <FloppyDisk className="h-3.5 w-3.5" />
            {saving ? "Saving..." : dirty ? "Save Workflows" : "Saved"}
          </button>
        </div>
      </div>

      <ProjectPolicyToggleBar projectSlug={project.slug} offline={offline} />

      {/* Node Palette Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-200 bg-zinc-50 px-4 py-2 text-xs dark:border-zinc-800/70 dark:bg-zinc-950/60">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="mr-1 text-[11px] text-zinc-500">Add Node:</span>
          <button
            type="button"
            disabled={offline}
            onClick={() => addNode("task")}
            className="inline-flex items-center gap-1 rounded-md border border-zinc-200 bg-white px-2 py-1 text-[11px] text-zinc-800 hover:border-zinc-300 disabled:opacity-40 dark:border-zinc-800 dark:bg-zinc-900/70 dark:text-zinc-200 dark:hover:border-zinc-700"
          >
            <Cpu className="h-3 w-3 text-sky-500 dark:text-sky-400" />
            Task
          </button>
          <button
            type="button"
            disabled={offline}
            onClick={() => addNode("approval")}
            className="inline-flex items-center gap-1 rounded-md border border-zinc-200 bg-white px-2 py-1 text-[11px] text-zinc-800 hover:border-zinc-300 disabled:opacity-40 dark:border-zinc-800 dark:bg-zinc-900/70 dark:text-zinc-200 dark:hover:border-zinc-700"
          >
            <ShieldCheck className="h-3 w-3 text-amber-500 dark:text-amber-400" />
            Approval Gate
          </button>
          <button
            type="button"
            disabled={offline}
            onClick={() => addNode("check")}
            className="inline-flex items-center gap-1 rounded-md border border-zinc-200 bg-white px-2 py-1 text-[11px] text-zinc-800 hover:border-zinc-300 disabled:opacity-40 dark:border-zinc-800 dark:bg-zinc-900/70 dark:text-zinc-200 dark:hover:border-zinc-700"
          >
            <TerminalWindow className="h-3 w-3 text-emerald-500 dark:text-emerald-400" />
            Check Gate
          </button>
          <button
            type="button"
            disabled={offline}
            onClick={() => addNode("end")}
            className="inline-flex items-center gap-1 rounded-md border border-zinc-200 bg-white px-2 py-1 text-[11px] text-zinc-800 hover:border-zinc-300 disabled:opacity-40 dark:border-zinc-800 dark:bg-zinc-900/70 dark:text-zinc-200 dark:hover:border-zinc-700"
          >
            <Flag className="h-3 w-3 text-zinc-500 dark:text-zinc-400" />
            End
          </button>
          <button
            type="button"
            disabled={offline}
            onClick={autoLayoutActiveWorkflow}
            className="ml-1 rounded-md border border-zinc-200 bg-white px-2 py-1 text-[11px] text-zinc-600 hover:text-zinc-900 disabled:opacity-40 dark:border-zinc-800 dark:bg-transparent dark:text-zinc-400 dark:hover:text-zinc-200"
          >
            Auto-Layout
          </button>
        </div>

        <div className="flex items-center gap-3 text-[11px]">
          {statusMessage && (
            <span className="text-emerald-600 dark:text-emerald-400">{statusMessage}</span>
          )}
          {error && <span className="text-rose-600 dark:text-rose-400">{error}</span>}
          <span className="text-zinc-500">
            Click a step to configure its CLI runtime &amp; model
          </span>
        </div>
      </div>

      {/* Canvas + Inspector Split */}
      <div className="grid min-h-0 flex-1 grid-cols-1 lg:grid-cols-[1fr_320px]">
        <div className="relative h-[440px] w-full border-b border-zinc-200 bg-zinc-50 lg:h-full lg:min-h-[420px] lg:border-r lg:border-b-0 dark:border-zinc-800/80 dark:bg-zinc-950">
          <ReactFlowProvider>
            <ReactFlow
              nodes={rfNodes}
              edges={rfEdges}
              nodeTypes={NODE_TYPES}
              onNodesChange={offline ? undefined : onNodesChange}
              onEdgesChange={offline ? undefined : onEdgesChange}
              onNodeDragStop={offline ? undefined : handleNodeDragStop}
              onConnect={offline ? undefined : handleConnect}
              onNodeClick={(_e, node) => {
                setSelectedNodeId(node.id);
                setSelectedEdgeId(null);
              }}
              onEdgeClick={(_e, edge) => {
                setSelectedEdgeId(edge.id);
                setSelectedNodeId(null);
              }}
              onPaneClick={() => {
                setSelectedNodeId(null);
                setSelectedEdgeId(null);
              }}
              fitView
              fitViewOptions={{ padding: 0.22, maxZoom: 1.05 }}
              colorMode={theme}
              proOptions={{ hideAttribution: true }}
            >
              <CanvasFitController
                triggerKey={`${project.slug}:${activeKey}:${layoutVersion}`}
              />
              <Background
                variant={BackgroundVariant.Dots}
                color={theme === "dark" ? "#3f3f46" : "#d4d4d8"}
                gap={20}
                size={1.4}
              />
              <Controls showInteractive={!offline} />
            </ReactFlow>
          </ReactFlowProvider>
        </div>

        {/* Node / Edge Inspector */}
        <aside className="overflow-y-auto bg-white p-4 dark:bg-zinc-950">
          {selectedNode ? (
            <div className="space-y-3.5">
              <div className="flex items-center justify-between border-b border-zinc-200 pb-2.5 dark:border-zinc-800/80">
                <div className="flex items-center gap-2">
                  <NodeIcon type={selectedNode.type} />
                  <span className="text-xs font-medium uppercase tracking-wider text-zinc-700 dark:text-zinc-300">
                    {selectedNode.type} Node
                  </span>
                </div>
                {selectedNode.type !== "start" && !offline && (
                  <button
                    type="button"
                    onClick={() => deleteNode(selectedNode.id)}
                    aria-label="Delete node"
                    className="rounded p-1 text-zinc-500 hover:bg-zinc-100 hover:text-rose-600 dark:hover:bg-zinc-900 dark:hover:text-rose-400"
                  >
                    <Trash className="h-3.5 w-3.5" />
                  </button>
                )}
              </div>

              <div>
                <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                  Step Label
                </label>
                <input
                  type="text"
                  disabled={offline}
                  value={selectedNode.label}
                  onChange={(e) =>
                    updateNodeField(selectedNode.id, { label: e.target.value })
                  }
                  className="mt-1 w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-100"
                />
              </div>

              {selectedNode.type === "task" && (
                <>
                  <div className="grid grid-cols-2 gap-2.5">
                    <div>
                      <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                        Stage
                      </label>
                      <select
                        disabled={offline}
                        value={
                          typeof selectedNode.config.stage === "string"
                            ? selectedNode.config.stage
                            : "IMPLEMENTING"
                        }
                        onChange={(e) =>
                          updateNodeField(selectedNode.id, {}, { stage: e.target.value })
                        }
                        className="mt-1 w-full rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-xs text-zinc-900 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-100"
                      >
                        <option value="PLANNING">PLANNING</option>
                        <option value="IMPLEMENTING">IMPLEMENTING</option>
                        <option value="REVIEWING">REVIEWING</option>
                      </select>
                    </div>
                    <div>
                      <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                        Access
                      </label>
                      <select
                        disabled={offline}
                        value={
                          typeof selectedNode.config.access === "string"
                            ? selectedNode.config.access
                            : "edit"
                        }
                        onChange={(e) =>
                          updateNodeField(selectedNode.id, {}, { access: e.target.value })
                        }
                        className="mt-1 w-full rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-xs text-zinc-900 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-100"
                      >
                        <option value="read_only">read_only</option>
                        <option value="edit">edit</option>
                      </select>
                    </div>
                  </div>

                  <div>
                    <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                      CLI Runtime
                    </label>
                    <select
                      disabled={offline}
                      value={selectedRuntime}
                      onChange={(e) =>
                        updateNodeField(
                          selectedNode.id,
                          {},
                          { runtime: e.target.value, model: "" },
                        )
                      }
                      className="mt-1 w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 text-xs text-zinc-900 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-100"
                    >
                      <option value="">Auto (Free-first policy)</option>
                      {providers.map((p) => (
                        <option key={p.runtime_id} value={p.runtime_id}>
                          {p.runtime_id}
                        </option>
                      ))}
                    </select>
                  </div>

                  <div>
                    <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                      Model
                    </label>
                    {availableModelsForRuntime.length > 0 ? (
                      <select
                        disabled={offline}
                        value={
                          typeof selectedNode.config.model === "string"
                            ? selectedNode.config.model
                            : ""
                        }
                        onChange={(e) =>
                          updateNodeField(
                            selectedNode.id,
                            {},
                            { model: e.target.value },
                          )
                        }
                        className="mt-1 w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 text-xs text-zinc-900 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-100"
                      >
                        <option value="">Default for runtime</option>
                        {availableModelsForRuntime.map((m) => (
                          <option key={m.model_id} value={m.model_id}>
                            {m.display_name} ({m.model_id})
                            {!m.enabled ? " [unavailable]" : ""}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <input
                        type="text"
                        disabled={offline}
                        placeholder="Optional model override"
                        value={
                          typeof selectedNode.config.model === "string"
                            ? selectedNode.config.model
                            : ""
                        }
                        onChange={(e) =>
                          updateNodeField(
                            selectedNode.id,
                            {},
                            { model: e.target.value },
                          )
                        }
                        className="mt-1 w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 text-xs text-zinc-900 placeholder-zinc-400 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-100 dark:placeholder-zinc-600"
                      />
                    )}
                  </div>

                  <div>
                    <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                      Account (optional)
                    </label>
                    <input
                      type="text"
                      disabled={offline}
                      placeholder="Auto / free-tier"
                      value={
                        typeof selectedNode.config.account === "string"
                          ? selectedNode.config.account
                          : ""
                      }
                      onChange={(e) =>
                        updateNodeField(
                          selectedNode.id,
                          {},
                          { account: e.target.value },
                        )
                      }
                      className="mt-1 w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 text-xs text-zinc-900 placeholder-zinc-400 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-100 dark:placeholder-zinc-600"
                    />
                  </div>

                  <div>
                    <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                      Prompt Template (optional)
                    </label>
                    <textarea
                      rows={3}
                      disabled={offline}
                      placeholder="Custom instructions appended to user prompt..."
                      value={
                        typeof selectedNode.config.prompt_template === "string"
                          ? selectedNode.config.prompt_template
                          : ""
                      }
                      onChange={(e) =>
                        updateNodeField(
                          selectedNode.id,
                          {},
                          { prompt_template: e.target.value },
                        )
                      }
                      className="mt-1 w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 text-xs text-zinc-800 placeholder-zinc-400 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-200 dark:placeholder-zinc-600"
                    />
                  </div>
                </>
              )}

              {selectedNode.type === "check" && (
                <>
                  <div>
                    <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                      Check Commands (empty = project defaults)
                    </label>
                    <textarea
                      rows={3}
                      disabled={offline}
                      placeholder="pytest&#10;npm test"
                      value={
                        Array.isArray(selectedNode.config.commands)
                          ? (selectedNode.config.commands as string[]).join("\n")
                          : ""
                      }
                      onChange={(e) =>
                        updateNodeField(
                          selectedNode.id,
                          {},
                          {
                            commands: e.target.value
                              .split(/\r?\n/)
                              .map((s) => s.trim())
                              .filter(Boolean),
                          },
                        )
                      }
                      className="mt-1 w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono text-xs text-zinc-800 placeholder-zinc-400 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-200 dark:placeholder-zinc-600"
                    />
                  </div>
                  <div>
                    <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                      Max Auto-Retries on Failure
                    </label>
                    <input
                      type="number"
                      min={0}
                      max={5}
                      disabled={offline}
                      value={
                        typeof selectedNode.config.max_retries === "number"
                          ? selectedNode.config.max_retries
                          : 2
                      }
                      onChange={(e) =>
                        updateNodeField(
                          selectedNode.id,
                          {},
                          { max_retries: Math.max(0, Number(e.target.value) || 0) },
                        )
                      }
                      className="mt-1 w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 text-xs text-zinc-900 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-100"
                    />
                  </div>
                </>
              )}

              {selectedNode.type === "approval" && (
                <p className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-xs leading-relaxed text-amber-800 dark:border-amber-500/20 dark:bg-amber-500/5 dark:text-amber-200/80">
                  Workflow pauses here and sends a Web Push notification until an
                  authorized device clicks Approve &amp; Continue.
                </p>
              )}
            </div>
          ) : selectedEdge ? (
            <div className="space-y-3.5">
              <div className="flex items-center justify-between border-b border-zinc-200 pb-2.5 dark:border-zinc-800/80">
                <span className="text-xs font-medium uppercase tracking-wider text-zinc-700 dark:text-zinc-300">
                  Transition Edge
                </span>
                {!offline && (
                  <button
                    type="button"
                    onClick={() => deleteEdge(selectedEdge.id)}
                    aria-label="Delete edge"
                    className="rounded p-1 text-zinc-500 hover:bg-zinc-100 hover:text-rose-600 dark:hover:bg-zinc-900 dark:hover:text-rose-400"
                  >
                    <Trash className="h-3.5 w-3.5" />
                  </button>
                )}
              </div>
              <div>
                <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                  Condition
                </label>
                <select
                  disabled={offline}
                  value={selectedEdge.condition}
                  onChange={(e) =>
                    updateEdgeField(selectedEdge.id, {
                      condition: e.target.value as WorkflowEdgeDef["condition"],
                    })
                  }
                  className="mt-1 w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 text-xs text-zinc-900 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-100"
                >
                  <option value="always">always</option>
                  <option value="on_pass">on_pass (Check green)</option>
                  <option value="on_fail">on_fail (Check retry)</option>
                </select>
              </div>
              <div>
                <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                  Label
                </label>
                <input
                  type="text"
                  disabled={offline}
                  value={selectedEdge.label}
                  onChange={(e) =>
                    updateEdgeField(selectedEdge.id, { label: e.target.value })
                  }
                  className="mt-1 w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 text-xs text-zinc-900 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-100"
                />
              </div>
            </div>
          ) : (
            <div className="space-y-3 text-xs text-zinc-600 dark:text-zinc-400">
              <h3 className="font-medium text-zinc-900 dark:text-zinc-200">
                {activeWorkflow.name}
              </h3>
              <p className="leading-relaxed text-zinc-500">
                {activeWorkflow.description ||
                  "Select any BPMN node or edge on the canvas to configure its CLI runtime, model, access mode, or check gates."}
              </p>
              <div className="rounded-lg border border-zinc-200 bg-zinc-50 p-3 text-[11px] text-zinc-600 dark:border-zinc-800/80 dark:bg-zinc-900/40 dark:text-zinc-400">
                <div className="font-medium text-zinc-800 dark:text-zinc-300">Tips</div>
                <ul className="mt-1.5 list-disc space-y-1 pl-4 text-zinc-500">
                  <li>Drag handles between steps to connect transitions.</li>
                  <li>Check gates have top green (pass) and bottom rose (fail) outputs.</li>
                  <li>Create separate workflows for Features, Bugs, or Refactors.</li>
                </ul>
              </div>
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}
