import { ConfirmButton } from '../components/ConfirmButton';
import { hasDraftChanges } from '../features/flow/editorIdentity';
import { useEffect, useRef, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { formatApiError, getExampleFlow, listExampleFlows, type ExampleFlowSummary } from '../api/client';
import { useStore } from '../store';
import { AIDraftReviewPanel } from '../components/AIDraftReviewPanel';
import { FlowCanvas, type FlowCanvasHandle } from '../components/FlowCanvas';
import { FlowChecklistPanel } from '../components/FlowChecklistPanel';
import { Sidebar } from '../components/Sidebar';
import { ValidationPanel } from '../components/ValidationPanel';
import { RecommendationDecisionPanel } from '../components/RecommendationDecisionPanel';
import { GuidedPlanBanner } from '../features/guided-task/GuidedPlanBanner';

const ignorePreviewChanges = () => {};

export function FlowBuilder() {
  const { id: projectId } = useParams();
  const canvas = useRef<FlowCanvasHandle>(null);
  const [searchParams, setSearchParams] = useSearchParams();
  const [preview, setPreview] = useState<{ projectId: string; flow: Record<string, unknown> } | null>(null);
  const showAIDraft = searchParams.get('ai') === '1';
  const setShowAIDraft = (open: boolean) => {
    const next = new URLSearchParams(searchParams);
    if (open) next.set('ai', '1');
    else {
      next.delete('ai');
      setPreview(null);
    }
    setSearchParams(next, { replace: true });
  };
  const [configuringNode, setConfiguringNode] = useState(false);
  const [focusedAtomId, setFocusedAtomId] = useState<string | null>(null);
  const [examples, setExamples] = useState<ExampleFlowSummary[]>([]);
  const [loadingExample, setLoadingExample] = useState('');
  const [canvasResetVersion, setCanvasResetVersion] = useState(0);
  const [focusedChecklistSlotId, setFocusedChecklistSlotId] = useState<string | null>(null);
  const [activeChecklistStep, setActiveChecklistStep] = useState<{
    scenarioId: string;
    slotId: string;
    label: string;
    templateIds: string[];
    recommendations: Array<{ template_id: string; tier: 'best' | 'recommended' | 'alternative' | 'off_path' }>;
  } | null>(null);
  const project = useStore((s) => s.project);
  const previewFlow = showAIDraft && preview?.projectId === project?.id ? preview?.flow : undefined;
  const flow = useStore((s) => s.flow);
  const flowVersion = useStore((s) => s.flowVersion);
  const flowLoadError = useStore((s) => s.flowLoadError);
  const selectProject = useStore((s) => s.selectProject);
  const compiledRevision = useStore((s) => s.readiness?.compiled_revision);
  const setFlow = useStore((s) => s.setFlow);
  const flowConflict = useStore((s) => s.flowConflict);
  const reloadFlow = useStore((s) => s.reloadFlow);
  const validation = useStore((s) => s.validation);
  const readOnly = useStore((s) => s.importStatus?.read_only ?? false);
  const dataSemantics = (flow.data_semantics as Record<string, unknown>) || {};
  const dataSet = useStore((s) => s.discoverResult?.dataset_id);
  const processedHb = dataSemantics.branch === 'vendor_processed_hb';
  const metadata = flow.metadata as { checklist?: { guided_task?: unknown } } | undefined;

  useEffect(() => {
    let active = true;
    listExampleFlows()
      .then((items) => {
        if (active) setExamples(items);
      })
      .catch(() => {
        if (active) setExamples([]);
      });
    return () => {
      active = false;
    };
  }, []);

  const dirty = useStore((s) => hasDraftChanges(s.flow, s.savedFlow));
  const downloadDraft = () => {
    const link = document.createElement('a');
    const url = URL.createObjectURL(new Blob([JSON.stringify(flow, null, 2)], { type: 'application/json' }));
    link.href = url; link.download = 'flow-draft.json'; link.click(); URL.revokeObjectURL(url);
  };

  const handleLoadExample = async (exampleId: string) => {
    if (readOnly || project?.id !== projectId) return;
    const draft = useStore.getState().flow;
    setLoadingExample(exampleId);
    try {
      const nextFlow = await getExampleFlow(exampleId);
      const current = useStore.getState();
      if (current.project?.id !== projectId || current.importStatus?.read_only) return;
      if (current.flow !== draft) {
        useStore.setState({ error: { message: 'The draft changed. Review it before loading the example again.' } });
        return;
      }
      setConfiguringNode(false);
      setFocusedAtomId(null);
      setFocusedChecklistSlotId(null);
      setActiveChecklistStep(null);
      setCanvasResetVersion((version) => version + 1);
      setFlow(structuredClone(nextFlow));
      useStore.setState({
        error: {
          kind: 'success', message: 'Example flow loaded',
          detail: `${String(nextFlow.flow_id || exampleId)} is ready to review and save.`,
        },
      });
    } catch (error) {
      useStore.setState({ error: { message: 'Example flow failed', detail: formatApiError(error) } });
    } finally {
      setLoadingExample('');
    }
  };

  const handleRiskSelect = (risk: Record<string, unknown>) => {
    const affectedObject = String(risk.affected_object || '');
    if (affectedObject.startsWith('checklist:')) {
      setConfiguringNode(false);
      setFocusedChecklistSlotId(affectedObject.slice('checklist:'.length));
    }
  };

  if (flowLoadError && project) {
    return (
      <section className="warning" role="alert">
        <p>Could not load the saved Flow. {flowLoadError}</p>
        <button type="button" className="ghost-button" onClick={() => void selectProject(project)}>Retry loading Flow</button>
      </section>
    );
  }

  return (
    <div className={`canvas-layout ${showAIDraft ? `reviewing-draft${previewFlow ? ' previewing-draft' : ''}` : configuringNode ? 'configuring-node' : ''}`}>
      <Sidebar
        onAdd={readOnly || previewFlow ? undefined : (atom) => canvas.current?.addTemplate(atom)}
        initialTemplateId={searchParams.get('template') ?? ''}
        highlightedTemplateIds={activeChecklistStep?.templateIds || []}
        checklistRecommendations={activeChecklistStep?.recommendations || []}
        activeChecklistLabel={activeChecklistStep?.label || ''}
        dataBranch={String(dataSemantics.branch || '')}
      />
      <div className="canvas-container">
        {flowConflict && (
          <div className="warning" role="alert">
            The saved Flow changed in another editor. Your draft is preserved here.
            <div className="button-group">
              <button type="button" className="ghost-button compact" onClick={downloadDraft}>Download draft</button>
              <button type="button" className="ghost-button compact" onClick={() => {
                if (window.confirm('Replace this draft with the saved Flow? Download your draft first to keep a copy.')) {
                  void reloadFlow();
                }
              }}>Reload saved Flow</button>
            </div>
          </div>
        )}
        {processedHb && (
          <div className="warning processed-hb-warning" role="status">
            Vendor-processed Hb · absolute units unverified · raw-intensity, optical-density, motion-correction, filtering, and MBLL claims are unavailable.
          </div>
        )}
        {project && project.id === projectId && (
          <GuidedPlanBanner key={project.id} projectId={project.id}
            flowVersion={flowVersion} compiledRevision={compiledRevision} />
        )}
        {previewFlow && <p className="flow-preview-banner" role="status">Draft preview · read only</p>}
        <FlowCanvas
          ref={canvas}
          key={previewFlow ? `preview-${String(previewFlow.flow_id)}` : canvasResetVersion}
          flow={previewFlow ?? flow}
          graphLabel={showAIDraft && !previewFlow ? 'Current Flow' : undefined}
          onChange={previewFlow ? ignorePreviewChanges : setFlow}
          readOnly={readOnly || Boolean(previewFlow)}
          focusedAtomId={previewFlow ? null : focusedAtomId}
          linkedAtomId={previewFlow ? null : searchParams.get('node')}
          activeChecklistStep={previewFlow ? null : activeChecklistStep}
          onInspectingChange={setConfiguringNode}
        />
      </div>
      {showAIDraft && project ? (
        <AIDraftReviewPanel
          key={project.id}
          projectId={project.id}
          projectName={project.name}
          currentFlow={flow}
          flowVersion={flowVersion}
          processedHb={processedHb || dataSet === 'vendor-processed-hb'}
          readOnly={readOnly}
          previewing={Boolean(previewFlow)}
          getEditorState={() => {
            const editor = useStore.getState();
            return editor.project?.id === project.id ? { flow: editor.flow, savedFlow: editor.savedFlow } : null;
          }}
          onPreview={(draft) => setPreview(draft ? { projectId: project.id, flow: draft } : null)}
          onApplied={(nextFlow, version) => {
            if (useStore.getState().project?.id !== project.id) return;
            setFlow(nextFlow);
            useStore.setState({
              flowVersion: version,
              savedFlow: useStore.getState().flow,
              flowConflict: false,
              error: { kind: 'success', message: 'AI draft applied', detail: 'Validate the applied Flow before compiling.' },
            });
          }}
          onClose={() => setShowAIDraft(false)}
        />
      ) : (
        !configuringNode && (
          <div className="flow-side-stack">
            {project && Boolean(metadata?.checklist?.guided_task) && (
              <Link className="ghost-button" to={`/projects/${project.id}/task`}>Back to guided task</Link>
            )}
            {examples.length > 0 && !readOnly && (
              <section className="workflow-panel example-flow-panel">
                <div className="section-heading compact">
                  <div>
                    <h3>Example Flow</h3>
                  </div>
                </div>
                <div className="example-flow-actions">
                  {examples.map((example) => (
                    <ConfirmButton
                      key={`${projectId}-${example.id}`}
                      className="ghost-button compact"
                      skipConfirmation={!dirty}
                      question={`Replace the current draft with “${example.label}”?`}
                      detail="Unsaved changes will be lost. Download a copy first if you need to keep them."
                      action="Replace draft"
                      extra={<button type="button" className="ghost-button" onClick={downloadDraft}>Download draft</button>}
                      onConfirm={() => handleLoadExample(example.id)}
                      disabled={!!loadingExample}
                    >
                      {loadingExample === example.id ? 'Loading…' : `${/^load /i.test(example.label) ? example.label : 'Load ' + example.label}${dirty ? '…' : ''}`}
                    </ConfirmButton>
                  ))}
                </div>
              </section>
            )}
            <FlowChecklistPanel
              flow={flow}
              onChange={setFlow}
              onFocusAtom={setFocusedAtomId}
              onActiveStepChange={setActiveChecklistStep}
              focusedSlotId={focusedChecklistSlotId}
              readOnly={readOnly}
            />
            {project && <RecommendationDecisionPanel projectId={project.id} />}
            <ValidationPanel
              result={validation}
              onOpenAIDraft={() => setShowAIDraft(true)}
              onRiskSelect={handleRiskSelect}
            />
          </div>
        )
      )}
    </div>
  );
}
