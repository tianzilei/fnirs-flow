import { countLabel } from '../utils/wording';
import { type CSSProperties, type ReactNode, forwardRef, useImperativeHandle, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import ReactFlow, {
  Background,
  Controls,
  Handle,
  MiniMap,
  Node,
  Edge,
  Position,
  ReactFlowInstance,
  addEdge,
  applyNodeChanges,
  applyEdgeChanges,
  useNodesState,
  useEdgesState,
  Connection,
  NodeChange,
  EdgeChange,
  NodeMouseHandler,
  NodeProps,
} from 'reactflow';
import {
  Activity,
  AlertTriangle,
  Braces,
  Cable,
  CircleDot,
  Database,
  FileOutput,
  FlaskConical,
  Gauge,
  Play,
  ShieldCheck,
  X,
} from 'lucide-react';
import 'reactflow/dist/style.css';
import { listAtomTemplates, listEmptyMarkerSpecs, listProjectDataFolders, type AtomTemplate, type EmptyMarkerSpec } from '../api/client';
import type { AIAcceptedAdvice } from '../api/client';
import {
  addMissingEmptyMarkerAtoms,
  addTemplateAtomToFlow,
  atomCollectionKey,
  asRecords,
  connectionProblem,
  displayedAtomPorts,
  findPort,
  flowAtoms as getFlowAtoms,
  getAtomInputStatuses,
  getAtomPorts,
  getOrderPolicy,
  nextEdgeId,
  previewEmptyRiskRemoval,
  removeUnconnectedAutoEmptyMarkerAtoms,
  withChecklistChoice,
  withOrderPolicy,
} from '../flow/atomFactory';
import { useModalDialog } from '../utils/useModalDialog';
import { ParameterPanel } from './ParameterPanel';
import { useStore } from '../store';
import {
  canvasPositions,
  shouldSyncNodeChanges,
  syncCanvasFlow as syncFlow,
} from '../features/flow/canvasModel';
import { shouldSyncEdgeChanges, toCanvasEdges as toEdges } from '../features/flow/edgeModel';
import {
  atomDisplayName,
  atomToDetailWithDefaults,
  type NodeDetail,
  parameterOptionsForNode,
  parameterSpecForNode,
  parameterTypeForValue,
  visibleParameterEntries,
} from '../features/flow/nodeModel';
import { deleteAtomCommand } from '../features/flow/commands';
import { selectAtomDetail } from '../features/flow/selectionModel';
import { StudyDesignEditor } from '../features/flow/StudyDesignEditor';
import { updateStudyDesignOverlays } from '../features/flow/studyDesignModel';

interface FlowCanvasProps {
  flow: Record<string, unknown>;
  onChange: (flow: Record<string, unknown>, layoutOnly?: boolean) => void;
  graphLabel?: string;
  readOnly?: boolean;
  focusedAtomId?: string | null;
  linkedAtomId?: string | null;
  activeChecklistStep?: { scenarioId: string; slotId: string; label?: string; templateIds: string[] } | null;
  onInspectingChange?: (inspecting: boolean) => void;
}

const fitOptions = { minZoom: 0.1, padding: 0.25 };

const nodeColors: Record<string, string> = {
  data: '#0f766e',
  design: '#2563eb',
  preprocessing: '#b45309',
  analysis: '#7c3aed',
  output: '#0284c7',
  validation: '#dc2626',
  export: '#57534e',
};

const categoryIcons: Record<string, typeof Database> = {
  data: Database,
  design: FlaskConical,
  preprocessing: Gauge,
  analysis: Activity,
  output: FileOutput,
  validation: ShieldCheck,
  export: Braces,
};

function FlowAtomNode({ data }: NodeProps<{ label: ReactNode }>) {
  return <>{data.label}</>;
}

const nodeTypes = {
  flowAtom: FlowAtomNode,
};

interface PortNeighbor {
  id: string;
  atomType: string;
  category: string;
  color: string;
}

interface PortConnectionHints {
  upstream: Record<string, PortNeighbor[]>;
  downstream: Record<string, PortNeighbor[]>;
}

const fallbackPortColors = {
  in: '#2563eb',
  out: '#0f766e',
};

function edgeSourceHandle(edge: Record<string, unknown>): string {
  return String(edge.source_handle || edge.sourceHandle || '');
}

function edgeTargetHandle(edge: Record<string, unknown>): string {
  return String(edge.target_handle || edge.targetHandle || '');
}

function atomTypeLabel(atom: Record<string, unknown> | undefined, fallbackId: string): string {
  return atom ? atomDisplayName(atom) : fallbackId;
}

function atomCategory(atom: Record<string, unknown> | undefined): string {
  return String(atom?.category || 'default');
}

function neighborForAtom(atom: Record<string, unknown> | undefined, fallbackId: string): PortNeighbor {
  const category = atomCategory(atom);
  return {
    id: String(atom?.id || fallbackId),
    atomType: atomTypeLabel(atom, fallbackId),
    category,
    color: nodeColors[category] || '#525252',
  };
}

function buildPortConnectionHints(atoms: Array<Record<string, unknown>>, edges: Array<Record<string, unknown>>) {
  const atomById = new Map(atoms.map((atom) => [String(atom.id), atom]));
  const hints = new Map<string, PortConnectionHints>();

  atoms.forEach((atom) => {
    hints.set(String(atom.id), { upstream: {}, downstream: {} });
  });

  edges.forEach((edge) => {
    const sourceId = String(edge.source || '');
    const targetId = String(edge.target || '');
    if (!sourceId || !targetId) return;

    const sourceAtom = atomById.get(sourceId);
    const targetAtom = atomById.get(targetId);
    const sourcePort = findPort(sourceAtom, edgeSourceHandle(edge), 'out');
    const targetPort = findPort(targetAtom, edgeTargetHandle(edge), 'in');
    const sourcePortName = String(edgeSourceHandle(edge) || sourcePort?.name || 'output');
    const targetPortName = String(edgeTargetHandle(edge) || targetPort?.name || 'input');

    const sourceHints = hints.get(sourceId);
    if (sourceHints) {
      sourceHints.downstream[sourcePortName] = [
        ...(sourceHints.downstream[sourcePortName] || []),
        neighborForAtom(targetAtom, targetId),
      ];
    }

    const targetHints = hints.get(targetId);
    if (targetHints) {
      targetHints.upstream[targetPortName] = [
        ...(targetHints.upstream[targetPortName] || []),
        neighborForAtom(sourceAtom, sourceId),
      ];
    }
  });

  return hints;
}

function portCount(atom: Record<string, unknown>, key: string, fallback: string) {
  return asRecords(atom[key]).length || asRecords(atom[fallback]).length || getAtomPorts(atom).filter((port) =>
    key === 'input_ports' ? port.direction === 'in' : port.direction === 'out'
  ).length;
}

function portHandleColor(neighbors: PortNeighbor[], direction: 'in' | 'out'): string {
  return neighbors[0]?.color || fallbackPortColors[direction];
}

function portHandleStyle(top: string, color: string, connected: boolean): CSSProperties {
  return {
    top,
    backgroundColor: color,
    boxShadow: connected ? `0 0 0 1px #fff, 0 0 0 3px ${color}` : `0 0 0 1px ${color}`,
  };
}

function portHandleTitle(
  port: { name: string; direction: 'in' | 'out'; schema: string },
  neighbors: PortNeighbor[]
): string {
  const directionLabel = port.direction === 'in' ? 'in' : 'out';
  const base = `${directionLabel} ${port.name}: ${port.schema}`;
  if (neighbors.length === 0) return `${base} - not connected`;
  const relation = port.direction === 'in' ? 'from' : 'to';
  const neighborLabels = neighbors.map((neighbor) => `${neighbor.atomType} (${neighbor.category})`).join(', ');
  return `${base} - ${relation} ${neighborLabels}`;
}

function NodeLabel({
  atom,
  missingInputs,
  emptyAtom,
  focused,
  portConnectionHints,
}: {
  atom: Record<string, unknown>;
  missingInputs: boolean;
  emptyAtom: boolean;
  focused: boolean;
  portConnectionHints: PortConnectionHints;
}) {
  const category = String(atom.category || 'node');
  const label = atomDisplayName(atom);
  const operation = String(atom.operation || atom.atom_type || '');
  const Icon = categoryIcons[category] || CircleDot;
  const inputPorts = getAtomPorts(atom).filter((port) => port.direction === 'in');
  const outputPorts = getAtomPorts(atom).filter((port) => port.direction === 'out');
  const handleTop = (index: number, total: number) => `${((index + 1) * 100) / (total + 1)}%`;

  return (
    <div className="flow-node-card">
      {inputPorts.map((port, index) => (
        (() => {
          const neighbors = portConnectionHints.upstream[port.name] || [];
          const color = portHandleColor(neighbors, 'in');
          return (
            <Handle
              key={`in-${port.name}`}
              type="target"
              id={port.name}
              position={Position.Left}
              className={`flow-port-handle flow-port-handle-in ${neighbors.length > 0 ? 'connected' : ''}`}
              style={portHandleStyle(handleTop(index, inputPorts.length), color, neighbors.length > 0)}
              title={portHandleTitle(port, neighbors)}
            />
          );
        })()
      ))}
      <div className="flow-node-topline">
        <span className="flow-node-icon" style={{ color: nodeColors[category] || '#525252' }}>
          <Icon size={15} strokeWidth={2.2} />
        </span>
        <span className="flow-node-category">{category}</span>
      </div>
      <div className="flow-node-title" title={label}>
        {label.split(/(?<=_)/).map((part, index) => <span key={index}>{part}<wbr /></span>)}
      </div>
      {operation && operation !== label && <div className="flow-node-operation" title={operation}>{operation}</div>}
      <div className="flow-node-meta">
        <span>{portCount(atom, 'input_ports', 'inputs')} in</span>
        <span>{portCount(atom, 'output_ports', 'outputs')} out</span>
      </div>
      {(missingInputs || emptyAtom || focused) && (
        <div className="flow-node-badges">
          {focused && <span>Checklist</span>}
          {missingInputs && <span>Missing input</span>}
          {emptyAtom && <span>Empty</span>}
        </div>
      )}
      {outputPorts.map((port, index) => (
        (() => {
          const neighbors = portConnectionHints.downstream[port.name] || [];
          const color = portHandleColor(neighbors, 'out');
          return (
            <Handle
              key={`out-${port.name}`}
              type="source"
              id={port.name}
              position={Position.Right}
              className={`flow-port-handle flow-port-handle-out ${neighbors.length > 0 ? 'connected' : ''}`}
              style={portHandleStyle(handleTop(index, outputPorts.length), color, neighbors.length > 0)}
              title={portHandleTitle(port, neighbors)}
            />
          );
        })()
      ))}
    </div>
  );
}

function toNodes(flow: Record<string, unknown>, selectedAtomId?: string, checklistAtomId?: string | null): Node[] {
  const flowAtoms = asRecords(flow.flow_atoms);
  const connectionHints = buildPortConnectionHints(flowAtoms, asRecords(flow.edges));
  const positions = canvasPositions(flowAtoms);
  return flowAtoms.map((atom, index) => ({
    ...(() => {
      const metadata = (atom.metadata as Record<string, unknown>) || {};
      const emptyAtom = atom.operation === 'empty_marker' || atom.atom_type === 'empty_marker' || metadata.empty_atom === true;
      const missingInputs = getAtomInputStatuses(flow, atom).some((input) => input.required && !input.connected);
      const focused = String(atom.id) === selectedAtomId;
      return {
        id: String(atom.id),
        type: 'flowAtom',
        position: positions[index],
        data: {
          label: (
            <NodeLabel
              atom={{ ...atom, ports: displayedAtomPorts(flow, atom) }}
              missingInputs={missingInputs}
              emptyAtom={emptyAtom}
              focused={String(atom.id) === checklistAtomId && focused}
              portConnectionHints={connectionHints.get(String(atom.id)) || { upstream: {}, downstream: {} }}
            />
          ),
        },
        style: {
          background: 'transparent',
          border: 'none',
          boxShadow: 'none',
          padding: 0,
          cursor: 'pointer',
        },
        className: `flow-node flow-node-${String(atom.category || 'default')} ${missingInputs ? 'flow-node-missing-inputs' : ''} ${emptyAtom ? 'flow-node-empty' : ''} ${focused ? 'flow-node-focused' : ''}`,
        sourcePosition: Position.Right,
        targetPosition: Position.Left,
      };
    })(),
  }));
}

export interface FlowCanvasHandle {
  addTemplate: (template: AtomTemplate) => void;
}

export const FlowCanvas = forwardRef<FlowCanvasHandle, FlowCanvasProps>(function FlowCanvas({
  flow,
  onChange,
  graphLabel,
  readOnly = false,
  focusedAtomId,
  linkedAtomId,
  activeChecklistStep,
  onInspectingChange,
}, ref) {
  const project = useStore((s) => s.project);
  const processedHb = ((flow.data_semantics as Record<string, unknown>) || {}).branch === 'vendor_processed_hb';
  const [nodes, setNodes] = useNodesState([]);
  const [edges, setEdges] = useEdgesState([]);
  const [selectedNode, setSelectedNode] = useState<NodeDetail | null>(null);
  const [reactFlowInstance, setReactFlowInstance] = useState<ReactFlowInstance | null>(null);
  const [connectionError, setConnectionError] = useState('');
  const [canvasNotice, setCanvasNotice] = useState('');
  const [emptyMarkerSpecs, setEmptyMarkerSpecs] = useState<EmptyMarkerSpec[]>([]);
  const [catalog, setCatalog] = useState<AtomTemplate[] | null>(null);
  const atomTemplates = useMemo(() => catalog ?? [], [catalog]);
  const [emptyRemovalPreview, setEmptyRemovalPreview] = useState<ReturnType<typeof previewEmptyRiskRemoval> | null>(null);
  const closeEmptyRemovalPreview = useCallback(() => setEmptyRemovalPreview(null), []);
  const emptyRemovalDialogRef = useModalDialog(emptyRemovalPreview !== null, closeEmptyRemovalPreview);
  const stageRef = useRef<HTMLDivElement>(null);
  const autoFit = useRef(true);
  const inspectionTitle = useRef<HTMLHeadingElement>(null);
  const handledFocus = useRef<string | null>(null);
  const requestedAtomId = focusedAtomId ?? linkedAtomId ?? null;
  const focusInOverview = Boolean(graphLabel && linkedAtomId && !focusedAtomId);
  // Update refs alongside each state write. Mirroring a previous render in a
  // later effect can undo a pending selection when React Flow measures nodes.
  const nodesRef = useRef<Node[]>([]);
  const edgesRef = useRef<Edge[]>([]);
  const nodeCount = nodes.length;
  const edgeCount = edges.length;
  const loadProjectFolders = useCallback(async (parent: string) => {
    if (!project?.id) return [];
    const result = await listProjectDataFolders(project.id, parent);
    return result.folders;
  }, [project?.id]);

  useEffect(() => {
    const nextNodes = toNodes(flow, selectedNode?.id, focusedAtomId);
    const nextEdges = toEdges(flow);
    nodesRef.current = nextNodes;
    edgesRef.current = nextEdges;
    setNodes(nextNodes);
    setEdges(nextEdges);
  }, [flow, focusedAtomId, selectedNode?.id, setNodes, setEdges]);

  // The plan banner and inspectors can resize the stage after the initial fit.
  // Leave an explicitly panned, zoomed or focused viewport alone.
  useEffect(() => {
    if (!reactFlowInstance || !stageRef.current) return;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        if (autoFit.current) reactFlowInstance.fitView(fitOptions);
      });
    });
    // React Flow may initialize while its node observer is delivering sizes.
    // Observe the parent in the next frame, outside that delivery cycle.
    const stage = stageRef.current;
    frame = requestAnimationFrame(() => observer.observe(stage));
    return () => {
      observer.disconnect();
      cancelAnimationFrame(frame);
    };
  }, [reactFlowInstance]);

  useEffect(() => {
    listEmptyMarkerSpecs()
      .then(setEmptyMarkerSpecs)
      .catch(() => setEmptyMarkerSpecs([]));
  }, []);

  useEffect(() => {
    let current = true;
    listAtomTemplates(true)
      .then((templates) => { if (current) setCatalog(templates); })
      .catch(() => { if (current) setCanvasNotice('Cannot load Atom defaults. Reload before requesting suggestions.'); });
    return () => { current = false; };
  }, []);

  const flowAtoms = useMemo(
    () => getFlowAtoms(flow),
    [flow]
  );
  const orderPolicy = useMemo(() => getOrderPolicy(flow), [flow]);

  useEffect(() => {
    if (!requestedAtomId) {
      handledFocus.current = null;
      return;
    }
    if (handledFocus.current === requestedAtomId) return;
    const detail = selectAtomDetail(flow, requestedAtomId, atomTemplates);
    if (!detail) return;
    handledFocus.current = requestedAtomId;
    setSelectedNode(detail);
    onInspectingChange?.(true);
    autoFit.current = focusInOverview;
  }, [atomTemplates, flow, focusInOverview, onInspectingChange, requestedAtomId]);

  const focusedNodeReady = Boolean(requestedAtomId && selectedNode?.id === requestedAtomId
    && nodes.some((node) => node.id === requestedAtomId));
  useEffect(() => {
    if (focusInOverview || !requestedAtomId || !focusedNodeReady || !reactFlowInstance) return;
    const frame = requestAnimationFrame(() => {
      const node = reactFlowInstance.getNode(requestedAtomId);
      if (!node) return;
      const { x, y } = node.position;
      reactFlowInstance.setCenter(x + (node.width ?? 180) / 2, y + (node.height ?? 80) / 2, { zoom: 1 });
    });
    return () => cancelAnimationFrame(frame);
  }, [focusInOverview, focusedNodeReady, reactFlowInstance, requestedAtomId]);

  const selectedAtomId = selectedNode?.id;
  useEffect(() => {
    if (linkedAtomId && selectedAtomId === linkedAtomId) {
      inspectionTitle.current?.focus({ preventScroll: true });
    }
  }, [linkedAtomId, selectedAtomId]);

  useEffect(() => {
    if (!selectedAtomId) return;
    const atom = flowAtoms.find((item) => String(item.id) === selectedAtomId);
    if (atom) setSelectedNode(atomToDetailWithDefaults(atom, atomTemplates));
  }, [atomTemplates, flowAtoms, selectedAtomId]);

  const onConnect = useCallback(
    (params: Connection) => {
      if (readOnly) return;
      if (processedHb) {
        const candidate = flowAtoms.find((atom) => String(atom.id) === String(params.target || ''));
        const operation = String(candidate?.operation || candidate?.atom_type || '');
        if (['optical_density', 'motion_correction', 'filtering', 'beer_lambert_law', 'mbll'].includes(operation)) {
          setConnectionError('Processed-Hb recordings cannot connect to raw-intensity preprocessing atoms.');
          return;
        }
      }
      const problem = connectionProblem(params, flowAtoms, edgesRef.current, orderPolicy);
      if (problem) {
        setConnectionError(problem);
        return;
      }
      const source = params.source;
      const target = params.target;
      if (!source || !target) return;
      const sourceAtom = flowAtoms.find((atom) => String(atom.id) === source);
      const targetAtom = flowAtoms.find((atom) => String(atom.id) === target);
      const sourcePort = findPort(sourceAtom, params.sourceHandle, 'out');
      const targetPort = findPort(targetAtom, params.targetHandle, 'in');
      const edgeId = nextEdgeId(edgesRef.current, source, target);
      const nextEdges = addEdge(
        {
          ...params,
          id: edgeId,
          source,
          target,
          sourceHandle: params.sourceHandle || sourcePort?.name,
          targetHandle: params.targetHandle || targetPort?.name,
          animated: true,
          className: 'flow-edge',
        },
        edgesRef.current
      );
      edgesRef.current = nextEdges;
      setEdges(nextEdges);
      setConnectionError('');
      onChange(syncFlow(flow, nodesRef.current, nextEdges));
    },
    [flow, flowAtoms, onChange, orderPolicy, processedHb, readOnly, setEdges]
  );

  const isValidConnection = useCallback(
    (connection: Connection) => {
      if (readOnly) return false;
      if (processedHb) {
        const candidate = flowAtoms.find((atom) => String(atom.id) === String(connection.target || ''));
        const operation = String(candidate?.operation || candidate?.atom_type || '');
        if (['optical_density', 'motion_correction', 'filtering', 'beer_lambert_law', 'mbll'].includes(operation)) return false;
      }
      return connectionProblem(connection, flowAtoms, edgesRef.current, orderPolicy) === null;
    },
    [flowAtoms, orderPolicy, processedHb, readOnly]
  );

  const toggleOrderRisk = useCallback(() => {
    if (readOnly) return;
    onChange(withOrderPolicy(flow, { allow_order_violations: !orderPolicy.allow_order_violations }));
  }, [flow, onChange, orderPolicy.allow_order_violations, readOnly]);

  const toggleEmptyRisk = useCallback(() => {
    if (readOnly) return;
    if (orderPolicy.allow_empty_edges) {
      const preview = previewEmptyRiskRemoval(flow);
      setEmptyRemovalPreview(preview);
      return;
    }
    const nextFlow = withOrderPolicy(flow, { allow_empty_edges: !orderPolicy.allow_empty_edges });
    onChange(
      !orderPolicy.allow_empty_edges
        ? addMissingEmptyMarkerAtoms(nextFlow, emptyMarkerSpecs)
        : removeUnconnectedAutoEmptyMarkerAtoms(nextFlow)
    );
  }, [emptyMarkerSpecs, flow, onChange, orderPolicy.allow_empty_edges, readOnly]);

  const applyEmptyRemoval = useCallback(() => {
    if (!emptyRemovalPreview) return;
    onChange(emptyRemovalPreview.flow);
    setEmptyRemovalPreview(null);
  }, [emptyRemovalPreview, onChange]);

  const handleNodesChange = useCallback(
    (changes: NodeChange[]) => {
      if (readOnly) return;
      const nextNodes = applyNodeChanges(changes, nodesRef.current);
      nodesRef.current = nextNodes;
      setNodes(nextNodes);
      if (shouldSyncNodeChanges(changes)) {
        const layoutOnly = !changes.some((change) => change.type === 'remove');
        const updated = syncFlow(flow, nextNodes, edgesRef.current);
        onChange(layoutOnly ? { ...flow, flow_atoms: updated.flow_atoms } : updated, layoutOnly);
      }
    },
    [flow, onChange, readOnly, setNodes]
  );

  const handleEdgesChange = useCallback(
    (changes: EdgeChange[]) => {
      if (readOnly) return;
      const nextEdges = applyEdgeChanges(changes, edgesRef.current);
      edgesRef.current = nextEdges;
      setEdges(nextEdges);
      if (shouldSyncEdgeChanges(changes)) {
        onChange(syncFlow(flow, nodesRef.current, nextEdges));
      }
    },
    [flow, onChange, readOnly, setEdges]
  );

  const onNodeClick: NodeMouseHandler = useCallback(
    (_, node) => {
      const detail = selectAtomDetail(flow, node.id, atomTemplates);
      if (detail) {
        setSelectedNode(detail);
        onInspectingChange?.(true);
      }
    },
    [atomTemplates, flow, onInspectingChange]
  );

  const onPaneClick = useCallback(() => {
    setSelectedNode(null);
    onInspectingChange?.(false);
  }, [onInspectingChange]);

  const deleteSelectedNode = useCallback(() => {
    if (readOnly || !selectedNode) return;
    const deleted = deleteAtomCommand(flow, selectedNode.id, nodesRef.current, edgesRef.current);
    const { nodes: nextNodes, edges: nextEdges } = deleted;
    nodesRef.current = nextNodes;
    edgesRef.current = nextEdges;
    setNodes(nextNodes);
    setEdges(nextEdges);
    setSelectedNode(null);
    onInspectingChange?.(false);
    onChange(deleted.flow);
  }, [flow, onChange, onInspectingChange, readOnly, selectedNode, setEdges, setNodes]);

  useEffect(() => {
    if (readOnly || !selectedNode) return undefined;

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Delete' && event.key !== 'Backspace') return;
      const target = event.target as HTMLElement | null;
      const tagName = target?.tagName.toLowerCase();
      const editingText = target?.isContentEditable || ['input', 'textarea', 'select'].includes(tagName || '');
      if (editingText) return;

      event.preventDefault();
      deleteSelectedNode();
    };

    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [deleteSelectedNode, readOnly, selectedNode]);

  const onDragOver = useCallback((event: React.DragEvent) => {
    event.preventDefault();
    event.dataTransfer.dropEffect = 'copy';
  }, []);

  const insertTemplate = useCallback(
    (template: AtomTemplate, position: Node['position']) => {
      if (readOnly) return;
      if (processedHb && !['frozen_manifest_discovery', 'read_vendor_processed_hb', 'ingest_frozen_events', 'regularize_processed_hb_time', 'compile_processed_hb_designs', 'fit_processed_hb_first_level', 'estimate_full_contrasts', 'write_processed_hb_derivatives'].includes(template.operation || template.id)) {
        setCanvasNotice('This atom is incompatible with the vendor processed-Hb branch.');
        return;
      }
      const added = addTemplateAtomToFlow(flow, template, position);
      let nextFlow = added.flow;
      const matchesActiveStep = activeChecklistStep?.templateIds.includes(template.id) ||
        activeChecklistStep?.templateIds.includes(template.operation);
      if (activeChecklistStep && !matchesActiveStep) {
        setCanvasNotice(`This atom is outside the selected checklist step: ${activeChecklistStep.label || activeChecklistStep.slotId}.`);
      } else {
        setCanvasNotice('');
      }
      if (activeChecklistStep && matchesActiveStep) {
        const atomKey = atomCollectionKey(nextFlow);
        const nextAtoms = asRecords(nextFlow[atomKey]).map((atom) => {
          if (String(atom.id) !== String(added.atom.id)) return atom;
          const metadata = (atom.metadata as Record<string, unknown>) || {};
          return { ...atom, metadata: { ...metadata, checklist_slot_id: activeChecklistStep.slotId } };
        });
        nextFlow = { ...nextFlow, [atomKey]: nextAtoms };
        nextFlow = withChecklistChoice(nextFlow, activeChecklistStep.scenarioId, activeChecklistStep.slotId, {
          template_id: template.id,
          atom_id: String(added.atom.id),
          skipped: false,
        });
      }
      onChange(nextFlow);
      return added.atom.id;
    },
    [activeChecklistStep, flow, onChange, processedHb, readOnly]
  );

  useImperativeHandle(ref, () => ({
    addTemplate(template) {
      // Keep additions outside existing cards and bring them into view.
      const x = nodesRef.current.reduce((right, node) => Math.max(right, node.position.x + 240), 0);
      if (insertTemplate(template, { x, y: 0 })) {
        autoFit.current = false;
        reactFlowInstance?.setCenter(x + 95, 60, { zoom: 1 });
      }
    },
  }), [insertTemplate, reactFlowInstance]);

  const onDrop = useCallback(
    (event: React.DragEvent) => {
      event.preventDefault();
      if (readOnly) return;
      if (!reactFlowInstance) return;

      const payload = event.dataTransfer.getData('application/atom-template');
      if (!payload) return;

      let template: AtomTemplate;
      try {
        const parsed = JSON.parse(payload) as unknown;
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          throw new Error('Atom template payload must be an object.');
        }
        template = parsed as AtomTemplate;
      } catch {
        setCanvasNotice('The dropped atom template is invalid. Refresh the library and try again.');
        return;
      }
      if (!template.id || !template.atom_type) {
        setCanvasNotice('The dropped atom template is missing its identifier or atom type.');
        return;
      }
      const position = reactFlowInstance.screenToFlowPosition({
        x: event.clientX,
        y: event.clientY,
      });
      insertTemplate(template, position);
    },
    [insertTemplate, reactFlowInstance, readOnly]
  );

  const isStudyDesign = selectedNode?.operation === 'study_design' || selectedNode?.template_id === 'study_design'
    || selectedNode?.atom_type === 'study_design';
  const studyDesign = {
    ...selectedNode?.parameters, ...selectedNode?.config, ...(flow.study_design as Record<string, unknown> | undefined),
  };

  function updateParameters(values: Record<string, unknown>, acceptance?: AIAcceptedAdvice) {
    if (readOnly || !selectedNode) return;
    const config = { ...selectedNode.config, ...values };
    const readiness_status = selectedNode.readiness_status === 'not_configured'
      ? 'configured' : selectedNode.readiness_status;
    setSelectedNode({ ...selectedNode, config, readiness_status });
    const flow_atoms = asRecords(flow.flow_atoms).map((atom) => {
      if (String(atom.id) !== selectedNode.id) return atom;
      const metadata = { ...(atom.metadata as Record<string, unknown>) };
      const sources = { ...(metadata.ai_parameter_sources as Record<string, AIAcceptedAdvice>) };
      for (const name of Object.keys(values)) {
        if (acceptance) sources[name] = acceptance;
        else delete sources[name];
      }
      if (Object.keys(sources).length) metadata.ai_parameter_sources = sources;
      else delete metadata.ai_parameter_sources;
      return { ...atom, metadata, config, readiness_status };
    });
    const updatedFlow = { ...flow, flow_atoms };
    onChange(isStudyDesign ? updateStudyDesignOverlays(updatedFlow, studyDesign, values) : updatedFlow);
  }

  return (
    <div className="flow-canvas-shell">
      <div ref={stageRef} className="flow-canvas-stage" onDragOver={onDragOver} onDrop={onDrop}>
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          onNodesChange={handleNodesChange}
          onEdgesChange={handleEdgesChange}
          onConnect={onConnect}
          isValidConnection={isValidConnection}
          onNodeClick={onNodeClick}
          onPaneClick={onPaneClick}
          onInit={setReactFlowInstance}
          onMoveStart={(event) => { if (event) autoFit.current = false; }}
          nodesDraggable={!readOnly}
          nodesConnectable={!readOnly}
          edgesUpdatable={!readOnly}
          deleteKeyCode={readOnly ? null : ['Backspace', 'Delete']}
          minZoom={0.1}
          fitView={!requestedAtomId || focusInOverview}
          fitViewOptions={fitOptions}
        >
          <Background color="#d7dee8" gap={18} />
          <Controls
            className="canvas-controls"
            fitViewOptions={fitOptions}
            onFitView={() => { autoFit.current = true; }}
            onZoomIn={() => { autoFit.current = false; }}
            onZoomOut={() => { autoFit.current = false; }}
          />
          <MiniMap className="canvas-minimap" pannable zoomable />
        </ReactFlow>
        <div className="canvas-status-pill" role="status">
          {graphLabel && <strong>{graphLabel}</strong>}
          <Play size={14} />
          <span>{countLabel(nodeCount, 'atom')}</span>
          <Cable size={14} />
          <span>{countLabel(edgeCount, 'link')}</span>
        </div>
        <div className="canvas-risk-controls">
          <button
            className={orderPolicy.allow_order_violations ? 'active' : ''}
            onClick={toggleOrderRisk}
            disabled={readOnly}
            aria-pressed={orderPolicy.allow_order_violations}
            title="Allow out-of-order links and flag them for review"
            type="button"
          >
            <AlertTriangle size={14} />
            <span>Allow out-of-order links</span>
          </button>
          <button
            className={orderPolicy.allow_empty_edges ? 'active' : ''}
            onClick={toggleEmptyRisk}
            disabled={readOnly || (!orderPolicy.allow_empty_edges && emptyMarkerSpecs.length === 0)}
            aria-pressed={orderPolicy.allow_empty_edges}
            title="Allow empty links and add any missing empty markers for review"
            type="button"
          >
            <CircleDot size={14} />
            <span>Allow empty links</span>
          </button>
        </div>
        {connectionError && (
          <div className="canvas-connection-error">
            <AlertTriangle size={14} />
            <span>{connectionError}</span>
          </div>
        )}
        {canvasNotice && (
          <div className="canvas-checklist-notice">
            <AlertTriangle size={14} />
            <span>{canvasNotice}</span>
          </div>
        )}
        {emptyRemovalPreview && (
          <div
            ref={emptyRemovalDialogRef}
            className="canvas-empty-removal-preview"
            role="dialog"
            aria-modal="true"
            aria-labelledby="empty-removal-title"
            aria-describedby="empty-removal-description"
            tabIndex={-1}
          >
            <strong id="empty-removal-title">Remove empty atoms and turn off empty links?</strong>
            <span id="empty-removal-description">
              Remove {emptyRemovalPreview.removed_atoms.length} empty atom{emptyRemovalPreview.removed_atoms.length === 1 ? '' : 's'}
              {emptyRemovalPreview.cleared_slots.length > 0 ? ` and clear ${emptyRemovalPreview.cleared_slots.length} skip marker${emptyRemovalPreview.cleared_slots.length === 1 ? '' : 's'}` : ''}.
            </span>
            <div>
              <button className="ghost-button compact" onClick={applyEmptyRemoval} type="button">Remove and turn off</button>
              <button className="ghost-button compact" onClick={closeEmptyRemovalPreview} type="button">Cancel</button>
            </div>
          </div>
        )}
        {nodeCount === 0 && (
          <div className="canvas-empty-hint">
            <CircleDot size={18} aria-hidden="true" />
            <span className="canvas-editing-hint">Select a Method Atom or drag it onto the canvas.</span>
          </div>
        )}
      </div>
      {selectedNode && (
        <aside className="inspection-panel">
          <div className="inspection-header">
            <button type="button" className="icon-button compact" onClick={onPaneClick} aria-label="Close inspector">
              <X size={16} aria-hidden="true" />
            </button>
            <span className="inspection-kicker">{selectedNode.category || 'atom'}</span>
            <h3 ref={inspectionTitle} tabIndex={-1}>{selectedNode.display_name}</h3>
            <p>{selectedNode.operation || 'No operation assigned'}</p>
          </div>
          <dl className="inspection-facts">
            <div>
              <dt>ID</dt>
              <dd>{selectedNode.id}</dd>
            </div>
            <div>
              <dt>Operation</dt>
              <dd>{selectedNode.operation || '-'}</dd>
            </div>
          </dl>
          {selectedNode.ports.length > 0 && (
            <section className="inspection-section">
              <h4>Ports: in / out</h4>
              {selectedNode.ports.map((port) => (
                <div key={`${port.direction}-${port.name}`} className={`port-row port-row-${port.direction}`}>
                  <span className={`port-dot ${port.direction}`} />
                  <span className={`port-direction-badge ${port.direction}`}>{port.direction}</span>
                  <span>{port.name}</span>
                  <code>{port.schema}</code>
                </div>
              ))}
            </section>
          )}
          <ParameterPanel
            aiProjectId={readOnly || catalog === null ? undefined : project?.id}
            title="Parameters"
            parameters={visibleParameterEntries(selectedNode)
              .filter(([name]) => !isStudyDesign || !['conditions', 'contrasts', 'excluded_event_conditions'].includes(name))
              .map(([name, value]) => {
              const spec = parameterSpecForNode(name, selectedNode, atomTemplates);
              return {
                name,
                type: String(spec.type || parameterTypeForValue(value)),
                value,
                unit: typeof spec.unit === 'string' ? spec.unit : undefined,
                control: typeof spec.control === 'string' ? spec.control : undefined,
                description: typeof spec.description === 'string' ? spec.description : undefined,
                placeholder: typeof spec.placeholder === 'string' ? spec.placeholder : undefined,
                optional: spec.required === false || (spec.required !== true && spec.optional === true),
                advanced: spec.advanced === true,
                source: typeof spec.source === 'string' ? spec.source : undefined,
                options: parameterOptionsForNode(name, value, selectedNode, atomTemplates),
                enum: Array.isArray(spec.enum) ? spec.enum : undefined,
                exclusiveMinimum: typeof spec.exclusiveMinimum === 'number' ? spec.exclusiveMinimum : undefined,
                step: typeof spec.step === 'number' ? spec.step : undefined,
                minimum: typeof spec.minimum === 'number' ? spec.minimum : undefined,
                maximum: typeof spec.maximum === 'number' ? spec.maximum : undefined,
                min: typeof spec.min === 'number' ? spec.min : undefined,
                max: typeof spec.max === 'number' ? spec.max : undefined,
                range: Array.isArray(spec.range) || (spec.range && typeof spec.range === 'object')
                  ? spec.range as [number, number] | { min?: number; max?: number; minimum?: number; maximum?: number }
                  : undefined,
              };
            })}
            onChange={(name, value) => updateParameters({ [name]: value })}
            onBulkChange={updateParameters}
            atomInfo={{
              atom_id: selectedNode.id,
              atom_type: selectedNode.atom_type,
              template_id: selectedNode.template_id,
              operation: selectedNode.operation,
              readiness_status: selectedNode.readiness_status,
            }}
            loadProjectFolders={project?.data_root ? loadProjectFolders : undefined}
          >
            {isStudyDesign && (
              <StudyDesignEditor key={selectedNode.id} projectId={project?.id} values={studyDesign}
                readOnly={readOnly} onChange={updateParameters} />
            )}
          </ParameterPanel>
          {!readOnly && selectedNode.readiness_status === 'not_configured' && (
            <button className="ghost-button" type="button" onClick={() => updateParameters({})}>
              Confirm settings
            </button>
          )}
        </aside>
      )}
    </div>
  );
});
