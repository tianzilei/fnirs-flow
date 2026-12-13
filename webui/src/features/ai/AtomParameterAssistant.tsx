import { useEffect, useRef, useState } from 'react';
import { Sparkles } from 'lucide-react';
import { formatApiError, suggestAtomParameters, type AIAcceptedAdvice, type AIAtomParameterAdvice } from '../../api/client';
import { useAISettings } from './settings';

interface AtomParameterAssistantProps {
  projectId: string;
  templateId: string;
  operation?: string;
  values: Record<string, unknown>;
  onApply: (patch: Record<string, unknown>, acceptance?: AIAcceptedAdvice) => void;
}

function displayValue(value: unknown) {
  if (value === undefined) return 'Unset';
  return typeof value === 'string' ? value : JSON.stringify(value);
}

export function AtomParameterAssistant({ projectId, templateId, operation, values, onApply }: AtomParameterAssistantProps) {
  const settings = useAISettings((state) => state.settings);
  const [intent, setIntent] = useState('');
  const [rate, setRate] = useState('');
  const [reviewer, setReviewer] = useState('');
  const [result, setResult] = useState<{ suggestion: AIAtomParameterAdvice; source: string } | null>(null);
  const [loading, setLoading] = useState(false);
  const [applied, setApplied] = useState(false);
  const [error, setError] = useState('');
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const source = JSON.stringify([values, settings, intent, rate]);
  const showRate = ['filtering', 'bandpass_filter', 'hpf_lpf_filter', 'bandpass', 'notch', 'lowpass', 'highpass']
    .includes(operation ?? '');
  const numericRate = rate ? Number(rate) : null;
  const rateValid = numericRate === null ? !showRate : Number.isFinite(numericRate) && numericRate > 0;

  async function ask() {
    if (settings.mode !== 'openai-compatible' || !rateValid) return;
    const controller = new AbortController();
    request.current = controller;
    setResult(null);
    setApplied(false);
    setError('');
    setLoading(true);
    try {
      const suggestion = await suggestAtomParameters(projectId, {
        provider_id: settings.provider_id,
        model: settings.model,
        template_id: templateId,
        current_values: values,
        intent: intent.trim(),
        sampling_rate_hz: numericRate,
      }, controller.signal);
      if (!controller.signal.aborted) setResult({ suggestion, source });
    } catch (failure) {
      if (!controller.signal.aborted) setError(formatApiError(failure));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  if (settings.mode !== 'openai-compatible' || Object.keys(values).length === 0) return null;
  const suggestion = result?.source === source ? result.suggestion : null;
  const changes = Object.entries(suggestion?.parameters ?? {}).filter(([name, value]) =>
    Object.prototype.hasOwnProperty.call(values, name) && displayValue(value) !== displayValue(values[name]),
  );

  return (
    <details className="webui-ai-panel">
      <summary><Sparkles size={16} aria-hidden="true" /> AI parameter suggestions</summary>
      <div className="webui-ai-body">
        <label>Analysis intent (optional)
          <textarea rows={2} maxLength={1600} value={intent} disabled={loading}
            onChange={(event) => setIntent(event.target.value)} placeholder="Describe the goal for this Atom." />
        </label>
        {showRate && (
          <label>Measured sampling rate in Hz
            <input type="number" min={0} step="any" value={rate} disabled={loading}
              onChange={(event) => setRate(event.target.value)} />
          </label>
        )}
        <p className="muted">Requesting suggestions sends the method, eligible parameter values, your instructions
          and any sampling rate you enter to {settings.provider_id}. Leave identifying information out of your instructions.</p>
        <button type="button" className="ghost-button compact" disabled={loading || !rateValid} onClick={ask}>
          {loading ? 'Checking parameters…' : 'Suggest parameters'}
        </button>
        {error && <p className="error-message" role="alert">{error}</p>}
        {result && !suggestion && !applied && <p role="status">Inputs changed. Request a new suggestion.</p>}
        {suggestion && (
          <div className="webui-ai-result">
            {changes.length > 0 ? (
              <dl>{changes.map(([name, value]) => (
                <div key={name}><dt>{name}</dt><dd><del>{displayValue(values[name])}</del> → <strong>{displayValue(value)}</strong></dd></div>
              ))}</dl>
            ) : <p>No parameter changes proposed.</p>}
            {suggestion.explanation && <p>{suggestion.explanation}</p>}
            {suggestion.questions.length > 0 && <ul>{suggestion.questions.map((question) => <li key={question}>{question}</li>)}</ul>}
            {suggestion.warnings?.map((warning) => <p className="warning" key={warning}>{warning}</p>)}
            {changes.length > 0 && suggestion.provenance && <label>Reviewer
              <input value={reviewer} maxLength={256} onChange={(event) => setReviewer(event.target.value)} />
            </label>}
            {changes.length > 0 && (
              <button type="button" className="ghost-button compact" disabled={Boolean(suggestion.provenance && !reviewer.trim())}
                onClick={() => {
                const applied = Object.fromEntries(changes);
                onApply(applied, suggestion.provenance ? {
                  provenance: suggestion.provenance, suggested: suggestion.parameters, applied,
                  accepted_by: reviewer.trim(), accepted_at: new Date().toISOString(),
                } : undefined);
                setResult(null);
                setApplied(true);
              }}>Apply parameter changes</button>
            )}
          </div>
        )}
        {applied && <p role="status">Parameters updated in the Flow editor.</p>}
      </div>
    </details>
  );
}
