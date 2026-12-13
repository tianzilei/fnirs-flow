interface DagNode {
  id: string;
  atom_type?: string;
  operation?: string;
}

interface DagLayerPreviewProps {
  layers?: DagNode[][];
  layerCount?: number;
  stepCount?: number;
}

export function DagLayerPreview({ layers, layerCount, stepCount }: DagLayerPreviewProps) {
  const totalLayers = layers?.length ?? layerCount;
  const totalSteps = stepCount ?? layers?.reduce((total, layer) => total + layer.length, 0);

  return (
    <section className="workflow-panel dag-layer-preview" aria-labelledby="execution-dag-title">
      <header className="section-heading">
        <div>
          <h3 id="execution-dag-title">Execution DAG</h3>
          <p className="muted">This directed acyclic graph (DAG) shows which steps depend on earlier layers.</p>
        </div>
        <ul className="dag-totals" aria-label="DAG totals">
          {totalLayers != null && <li><strong>{totalLayers}</strong> {totalLayers === 1 ? 'layer' : 'layers'}</li>}
          {totalSteps != null && <li><strong>{totalSteps}</strong> {totalSteps === 1 ? 'step' : 'steps'}</li>}
        </ul>
      </header>
      {layers?.length ? (
        <details className="dag-disclosure">
          <summary>Execution layers</summary>
          <ol className="dag-layers">
            {layers.map((layer, index) => (
              <li key={index}>
                <details className="dag-layer">
                  <summary>
                    <strong>Layer {index + 1}</strong>
                    <span className="muted">{layer.length} {layer.length === 1 ? 'step' : 'steps'}</span>
                  </summary>
                  <ol className="dag-steps">
                    {layer.map((node, nodeIndex) => (
                      <li key={node.id || nodeIndex}>
                        <dl className="dag-step-fields">
                          <div><dt>Step ID</dt><dd><code>{node.id}</code></dd></div>
                          {node.operation && <div><dt>Operation</dt><dd><code>{node.operation}</code></dd></div>}
                          {node.atom_type && <div><dt>Atom type</dt><dd><code>{node.atom_type}</code></dd></div>}
                        </dl>
                      </li>
                    ))}
                  </ol>
                </details>
              </li>
            ))}
          </ol>
        </details>
      ) : (
        <p className="muted">{layers ? 'No execution layers found.' : 'Layer details are unavailable for this compilation.'}</p>
      )}
    </section>
  );
}
