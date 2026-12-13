import { Fragment, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Plus, Trash2 } from 'lucide-react';
import { getProjectTaskEvents } from '../../api/client';
import { useAsyncResource } from '../../utils/useAsyncResource';
import {
  conditionName,
  contrastName,
  contrastWeights,
  namedContrast,
  parseContrastWeight,
  studyConditions,
  studyContrasts,
} from './studyDesignModel';

function WeightInput({ label, value, disabled, onChange }: {
  label: string;
  value: number;
  disabled: boolean;
  onChange: (value: number) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  // Keep the entire edit local so a rejected separator never turns 0。5 into 05.
  const weight = draft === null ? value : draft === '' ? 0 : parseContrastWeight(draft);
  const invalid = weight === null && !/^[+-]?\.?$/.test(draft ?? '');
  function commit() {
    if (draft === null) return;
    if (weight !== null && weight !== value) onChange(weight);
    setDraft(null);
  }

  return (
    <input type="text" inputMode="decimal" role="spinbutton" aria-valuenow={weight ?? value}
      aria-invalid={invalid} title={invalid ? 'Use digits 0–9 and a period, for example 0.5.' : undefined}
      aria-label={label} disabled={disabled} autoComplete="off"
      value={draft ?? value} placeholder="0"
      onMouseDown={(event) => {
        // WebKit otherwise moves the caret after the initial focus selection.
        if (event.button !== 0 || event.currentTarget === document.activeElement) return;
        event.preventDefault();
        event.currentTarget.focus();
      }}
      onFocus={(event) => event.currentTarget.select()}
      onBlur={commit}
      onKeyDown={(event) => {
        if (event.nativeEvent.isComposing) return;
        // Tab at the last control can leave focus in the field in Firefox.
        if (event.key === 'Tab' || event.key === 'Enter') {
          commit();
          return;
        }
        if (weight === null || (event.key !== 'ArrowUp' && event.key !== 'ArrowDown')) return;
        event.preventDefault();
        setDraft(null);
        onChange(weight + (event.key === 'ArrowUp' ? 1 : -1));
      }}
      onChange={(event) => setDraft(event.currentTarget.value)}
    />
  );
}

export function StudyDesignEditor({ projectId, values, readOnly, onChange }: {
  projectId?: string;
  values: Record<string, unknown>;
  readOnly: boolean;
  onChange: (changes: Record<string, unknown>) => void;
}) {
  const [reload, setReload] = useState(0);
  const load = useMemo(() => projectId ? (signal: AbortSignal) => getProjectTaskEvents(projectId, signal) : null,
    [projectId, reload]);
  const { data: events, error, loading } = useAsyncResource(load);
  const storedConditions = studyConditions(values.conditions);
  const names = [...new Set(storedConditions.map(conditionName).filter(Boolean))];
  const contrasts = studyContrasts(values.contrasts);
  const labels = events?.labels ?? [];
  const observed = new Set(labels.map((label) => label.name));
  const unobserved = names.filter((name) => !observed.has(name));
  const excluded = studyConditions(values.excluded_event_conditions).map(conditionName);

  function changeCondition(name: string, checked: boolean) {
    const conditions = checked ? [...storedConditions, { name }]
      : storedConditions.filter((condition) => conditionName(condition) !== name);
    const nextNames = [...new Set(conditions.map(conditionName).filter(Boolean))];
    const nextExclusions = [...new Set([...excluded, ...observed])].filter((label) => !nextNames.includes(label));
    onChange({
      conditions,
      excluded_event_conditions: nextExclusions,
      contrasts: contrasts.map((contrast) => namedContrast(contrast, nextNames, contrastWeights(contrast, names))),
    });
  }

  function addContrast() {
    let number = contrasts.length + 1;
    const existing = new Set(contrasts.map(contrastName));
    while (existing.has(`Contrast ${number}`)) number += 1;
    onChange({ contrasts: [...contrasts, namedContrast({}, names, new Map(), `Contrast ${number}`)] });
  }

  function editContrast(index: number, definition: ReturnType<typeof namedContrast>) {
    onChange({ contrasts: contrasts.map((contrast, position) => position === index ? definition : contrast) });
  }

  const contrastNames = contrasts.map((contrast) => contrastName(contrast).trim());
  const duplicateNames = contrastNames.some((name, index) => name && contrastNames.indexOf(name) !== index);
  const missingNames = contrastNames.some((name) => !name);
  const emptyContrast = contrasts.some((contrast) => {
    const weights = contrastWeights(contrast, names);
    return !names.some((name) => weights.get(name));
  });

  return (
    <div className="study-design-editor">
      <fieldset className="study-design-conditions">
        <legend>Conditions</legend>
        {loading && <p role="status">Reading event labels…</p>}
        {error && (
          <div className="warning" role="alert">
            <p>{error}</p>
            <button type="button" className="ghost-button compact" onClick={() => setReload((count) => count + 1)}>
              Retry event labels
            </button>
          </div>
        )}
        {events && labels.length === 0 && (
          <p>No event labels are available. Check the discovered recordings in{' '}
            <Link to={`/projects/${projectId}/data`}>Data Workspace</Link>.
          </p>
        )}
        {labels.length > 0 && <p>Unselected event labels are excluded when you change the selection.</p>}
        {events && events.unreadable_recordings > 0 && (
          <p role="status">Events could not be read for {events.unreadable_recordings} of {events.recordings} recordings.</p>
        )}
        <div className="study-design-event-labels">
          {labels.map((label) => (
            <label key={label.name}>
              <input type="checkbox" checked={names.includes(label.name)} disabled={readOnly}
                onChange={(event) => changeCondition(label.name, event.currentTarget.checked)} />
              <span>{label.name}</span>
              <small>{label.recordings}/{events?.recordings} recordings</small>
            </label>
          ))}
          {unobserved.map((name) => (
            <label key={name}>
              <input type="checkbox" checked disabled={readOnly || !events || labels.length === 0}
                onChange={() => changeCondition(name, false)} />
              <span>{name}</span>
              {events && <small>Absent from recorded events</small>}
            </label>
          ))}
        </div>
      </fieldset>

      <section className="study-design-contrasts">
        <div className="study-design-heading">
          <h4>Contrasts</h4>
          {!readOnly && (
            <button type="button" className="ghost-button compact" disabled={!names.length} onClick={addContrast}>
              <Plus size={14} aria-hidden="true" /> Add contrast
            </button>
          )}
        </div>
        {names.length === 0 && <p>Select the conditions to use in your contrasts.</p>}
        {names.length > 0 && contrasts.length > 0 && (
          <table className="study-design-weights" aria-label="Contrast weights">
            <thead className="visually-hidden">
              <tr>
                <th scope="col">Contrast name</th>
                {names.map((name) => <th scope="col" key={name}>{name}</th>)}
              </tr>
            </thead>
            <tbody>
              {contrasts.map((contrast, index) => {
                const name = contrastName(contrast);
                const weights = contrastWeights(contrast, names);
                const rowLabel = `Contrast ${index + 1}`;
                return (
                  <tr key={index}>
                    <td className="study-design-contrast-name">
                      <input aria-label={`Name for contrast ${index + 1}`} value={name}
                        readOnly={readOnly} placeholder={rowLabel}
                        onChange={(event) => editContrast(index, namedContrast(contrast, names, weights, event.currentTarget.value))}
                      />
                      {!readOnly && (
                        <button type="button" className="icon-button compact"
                          aria-label={`Remove contrast ${index + 1}`} title={`Remove ${name || rowLabel}`}
                          onClick={() => onChange({ contrasts: contrasts.filter((_, position) => position !== index) })}>
                          <Trash2 size={15} aria-hidden="true" />
                        </button>
                      )}
                    </td>
                    {names.map((condition) => (
                      <td key={condition}>
                        <span aria-hidden="true">
                          {condition.split(/(?<=\/)/).map((part, index) => (
                            <Fragment key={index}>{index > 0 && <wbr />}{part}</Fragment>
                          ))}
                        </span>
                        <WeightInput label={`Weight for ${condition} in contrast ${index + 1}`}
                          value={weights.get(condition) ?? 0} disabled={readOnly}
                          onChange={(weight) => {
                            if (weight !== (weights.get(condition) ?? 0)) {
                              weights.set(condition, weight);
                              editContrast(index, namedContrast(contrast, names, weights));
                            }
                          }}
                        />
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
        {(duplicateNames || missingNames) && <p className="warning">Give each contrast a unique, nonempty name.</p>}
        {emptyContrast && names.length > 0 && <p className="warning">Each contrast needs at least one nonzero weight.</p>}
      </section>
    </div>
  );
}
