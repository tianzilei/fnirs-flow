import { useEffect, useRef, useState } from 'react';
import { Check, Copy, Download } from 'lucide-react';
import { useProjectResults } from '../results/useProjectResults';

export function MethodsPanel({ projectId, runId }: { projectId: string; runId: string }) {
  const [reload, setReload] = useState(0);
  const { data, loading, error } = useProjectResults(projectId, 'methods', reload, runId || undefined);
  const file = data?.files?.[0];
  const recorded = Boolean(runId || file?.path?.startsWith('derivatives/'));
  const text = typeof file?.data === 'string' ? file.data : '';
  const [copyState, setCopyState] = useState<'ready' | 'copied' | 'manual'>('ready');
  const preview = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (copyState !== 'copied') return;
    const timer = window.setTimeout(() => setCopyState('ready'), 2200);
    return () => window.clearTimeout(timer);
  }, [copyState]);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopyState('copied');
    } catch {
      if (!preview.current) return;
      preview.current.focus();
      window.getSelection()?.selectAllChildren(preview.current);
      setCopyState('manual');
    }
  };

  const download = () => {
    const url = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'methods.txt';
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  return (
    <section className="workflow-panel package-panel methods-panel" aria-labelledby="methods-title">
      <header className="methods-header">
        <div>
          <h3 id="methods-title">Methods and references</h3>
          <p>{recorded ? 'Recorded procedures and parameters' : 'Planned procedures and parameters'} · Plain text</p>
        </div>
        {text && (
          <div className="page-actions">
            <button className="ghost-button" type="button" onClick={copy}>
              {copyState === 'copied' ? <Check size={16} aria-hidden="true" /> : <Copy size={16} aria-hidden="true" />}
              <span aria-live="polite">{copyState === 'copied' ? 'Copied' : 'Copy text'}</span>
            </button>
            <button className="ghost-button" type="button" onClick={download}>
              <Download size={16} aria-hidden="true" /> Download TXT
            </button>
          </div>
        )}
      </header>
      {loading ? <p role="status">Loading methods…</p> : error ? (
        <div>
          <p role="alert">Could not load methods. {error}</p>
          <button className="ghost-button" type="button" onClick={() => setReload(n => n + 1)}>Retry methods</button>
        </div>
      ) : text ? (
        <>
          {copyState === 'manual' && <p role="status">The text is selected. Use your device’s Copy command.</p>}
          <div className="methods-preview" role="region" aria-label="Methods text" tabIndex={0} ref={preview}>{text}</div>
        </>
      ) : <p>{file?.rows_truncated ? 'The report is too large to preview. Open methods.txt in the ZIP.'
        : recorded ? 'This run has no saved methods report.' : 'No analysis steps are available for this plan.'}</p>}
    </section>
  );
}
