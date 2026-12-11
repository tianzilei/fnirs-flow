import { useEffect, useRef, useState } from 'react';
import { Sparkles } from 'lucide-react';
import { formatApiError, suggestParticipantMapping, type AIParticipantAdvice } from '../../api/client';
import { SelectMenu } from '../../components/SelectMenu';
import { useAISettings } from './settings';

interface ParticipantMappingAssistantProps {
  projectId: string;
  path: string;
  onApply: (mapping: { id: string; group: string; label: string }) => void;
}

export function ParticipantMappingAssistant({ projectId, path, onApply }: ParticipantMappingAssistantProps) {
  const settings = useAISettings((state) => state.settings);
  const [intent, setIntent] = useState('');
  const [suggestion, setSuggestion] = useState<AIParticipantAdvice | null>(null);
  const [group, setGroup] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [applied, setApplied] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function ask() {
    if (settings.mode !== 'openai-compatible' || !path || !intent.trim()) return;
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
        <p className="muted">The model receives the table headers and your instructions. Enter grouping rules without participant values.</p>
        <button type="button" className="ghost-button compact" disabled={loading || !path || !intent.trim()} onClick={ask}>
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
            <button type="button" className="ghost-button compact" disabled={!id || !groupReady || applied}
              onClick={() => { if (id) onApply({ id, group, label }); setApplied(true); }}>
              {group ? 'Use suggested mapping' : 'Use ID and label only'}
            </button>
            {applied && <p role="status">Import fields updated. Review them and select Import Table.</p>}
          </div>
        )}
      </div>
    </details>
  );
}
