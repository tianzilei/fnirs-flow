import { useEffect, useRef, useState } from 'react';
import { Sparkles } from 'lucide-react';
import { formatApiError, suggestParticipantMapping, type AIAcceptedAdvice, type AIParticipantAdvice } from '../../api/client';
import { SelectMenu } from '../../components/SelectMenu';
import { useAISettings } from './settings';

interface ParticipantMappingAssistantProps {
  projectId: string;
  path: string;
  onApply: (mapping: { id: string; group: string; label: string }, acceptance?: AIAcceptedAdvice) => void;
}

export function ParticipantMappingAssistant({ projectId, path, onApply }: ParticipantMappingAssistantProps) {
  const settings = useAISettings((state) => state.settings);
  const [intent, setIntent] = useState('');
  const [shareHeaders, setShareHeaders] = useState(false);
  const [reviewer, setReviewer] = useState('');
  const [suggestion, setSuggestion] = useState<AIParticipantAdvice | null>(null);
  const [group, setGroup] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [applied, setApplied] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function ask() {
    if (settings.mode !== 'openai-compatible' || !path || !intent.trim() || !shareHeaders) return;
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setError('');
    setSuggestion(null);
    setApplied(false);
    try {
      const result = await suggestParticipantMapping(projectId, {
        provider_id: settings.provider_id,
        model: settings.model,
        path,
        grouping_intent: intent.trim(),
        allow_header_sharing: true,
      }, controller.signal);
      if (controller.signal.aborted) return;
      setSuggestion(result);
      setGroup(result.column_map.group_column ?? '');
    } catch (failure) {
      if (!controller.signal.aborted) setError(formatApiError(failure));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  if (settings.mode !== 'openai-compatible') return null;
  const candidates = suggestion?.group_candidates ?? [];
  const groupReady = !candidates.length || Boolean(group);
  const id = suggestion?.column_map.id_column;
  const label = suggestion?.column_map.label_column ?? '';

  return (
    <details className="webui-ai-panel">
      <summary><Sparkles size={16} aria-hidden="true" /> AI-assisted metadata import</summary>
      <div className="webui-ai-body">
        <label>How should participants be grouped?
          <textarea rows={3} maxLength={1600} value={intent} disabled={loading}
            onChange={(event) => {
              setIntent(event.target.value);
              setSuggestion(null);
              setApplied(false);
              setError('');
            }}
            placeholder="Use cohort membership for groups and the outcome column for labels." />
        </label>
        <label>
          <input type="checkbox" checked={shareHeaders} disabled={loading}
            onChange={(event) => setShareHeaders(event.target.checked)} />
          Share column names and these instructions with the selected provider
        </label>
        <p className="muted">Column names can contain identifying information. The server removes common sensitive headers.</p>
        <button type="button" className="ghost-button compact" disabled={loading || !path || !intent.trim() || !shareHeaders} onClick={ask}>
          {loading ? 'Reviewing headers…' : 'Suggest column mapping'}
        </button>
        {error && <p className="error-message" role="alert">{error}</p>}
        {suggestion && (
          <div className="webui-ai-result">
            <dl>
              <div><dt>Participant ID</dt><dd>{id ?? 'Choose manually'}</dd></div>
              <div><dt>Group</dt><dd>{group || 'Unmapped'}</dd></div>
              <div><dt>Outcome label</dt><dd>{label || 'Unmapped'}</dd></div>
            </dl>
            {candidates.length > 0 && (
              <label>Choose a grouping column
                <SelectMenu aria-label="Choose a grouping column" value={group}
                  onChange={(value) => { setGroup(value); setApplied(false); }}
                  options={[{ value: '', label: 'Select a column…', disabled: true },
                    ...candidates.map((value) => ({ value, label: value }))]} />
              </label>
            )}
            {suggestion.explanation && <p>{suggestion.explanation}</p>}
            {suggestion.questions.length > 0 && <ul>{suggestion.questions.map((question) => <li key={question}>{question}</li>)}</ul>}
            {!!suggestion.withheld_header_count && <p>{suggestion.withheld_header_count} sensitive column names withheld.</p>}
            {suggestion.provenance && <label>Reviewer
              <input value={reviewer} maxLength={256} onChange={(event) => setReviewer(event.target.value)} />
            </label>}
            <button type="button" className="ghost-button compact"
              disabled={!id || !groupReady || applied || Boolean(suggestion.provenance && !reviewer.trim())}
              onClick={() => {
                if (!id) return;
                onApply({ id, group, label }, suggestion.provenance ? {
                  provenance: suggestion.provenance,
                  suggested: { ...suggestion.column_map, group_candidates: candidates },
                  applied: { id_column: id, group_column: group || null, label_column: label || null },
                  accepted_by: reviewer.trim(), accepted_at: new Date().toISOString(),
                } : undefined);
                setApplied(true);
              }}>
              {group ? 'Use suggested mapping' : 'Use ID and label only'}
            </button>
            {applied && <p role="status">Import fields updated. Review them and select Import table.</p>}
          </div>
        )}
      </div>
    </details>
  );
}
