import { parseDecimal, parseParameterJson } from '../utils/numericInput';
import { optionLabel, parameterCopy } from '../features/flow/parameterCopy';
import { countLabel } from '../utils/wording';
import { useId, useRef, useState, type ReactNode } from 'react';
import { ChevronDown, ChevronLeft, Download, FolderOpen, Upload } from 'lucide-react';
import {
  buildParameterDataJson,
  parseParameterData,
  shouldUseBulkParameterIO,
} from '../flow/parameterBulkIO';
import { SelectMenu } from './SelectMenu';
import { AtomParameterAssistant } from '../features/ai/AtomParameterAssistant';
import type { AIAcceptedAdvice } from '../api/client';

interface AtomInfo {
  atom_id?: string;
  atom_type?: string;
  template_id?: string;
  operation?: string;
  evidence_refs?: string[];
  readiness_status?: string;
  backend_id?: string;
  available_backends?: string[];
}

interface Parameter {
  name: string;
  type: string;
  value: unknown;
  control?: string;
  description?: string;
  unit?: string;
  placeholder?: string;
  optional?: boolean;
  advanced?: boolean;
  modified?: boolean;
  source?: string;  // 'template_default' | 'user_override' | 'evidence'
  options?: unknown[];
  enum?: unknown[];
  minimum?: number;
  maximum?: number;
  exclusiveMinimum?: number;
  step?: number;
  min?: number;
  max?: number;
  range?: [number, number] | { min?: number; max?: number; minimum?: number; maximum?: number };
}

interface NormalizedOption {
  key: string;
  label: string;
  value: unknown;
}

interface ProjectDataFolder {
  name: string;
  path: string;
  has_children: boolean;
}

interface ParameterPanelProps {
  title: string;
  parameters: Parameter[];
  onChange: (name: string, value: unknown) => void;
  onBulkChange?: (values: Record<string, unknown>, acceptance?: AIAcceptedAdvice) => void;
  defaultCollapsed?: boolean;
  warnings?: string[];
  atomInfo?: AtomInfo;
  aiProjectId?: string;
  loadProjectFolders?: (parent: string) => Promise<ProjectDataFolder[]>;
  children?: ReactNode;
}

type ParameterKind = 'boolean' | 'number' | 'number-list' | 'text';

function isPathParameter(param: Parameter): boolean {
  if (param.control) return param.control === 'path';
  if (typeof param.value !== 'string') return false;
  return /(^|_)(path|file|dir|folder|directory|csv|tsv|snirf|bids_dir|reference_dir)$/i.test(param.name);
}

function normalizeRelativePathInput(value: string): string | null {
  const raw = value.trim();
  if (!raw) return '';
  if (/^(?:[A-Za-z]:[\\/]|\/|\\\\|~|[a-z][a-z0-9+.-]*:\/\/)/i.test(raw)) return null;
  const normalized = raw.replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
  const parts = normalized.split('/');
  if (parts.some((part) => !part || part === '.' || part === '..' || part.includes(':'))) return null;
  return parts.join('/');
}

function parentFolder(path: string): string {
  const parts = path.split('/').filter(Boolean);
  parts.pop();
  return parts.join('/');
}

function applyFolderSelection(currentValue: unknown, folderPath: string): string {
  const current = String(currentValue ?? '').replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
  const fileName = current.split('/').pop() || '';
  if (fileName.includes('.') && folderPath) return `${folderPath}/${fileName}`;
  if (fileName.includes('.') && !folderPath) return fileName;
  return folderPath;
}

function valueKind(value: unknown): ParameterKind {
  if (typeof value === 'boolean') return 'boolean';
  if (typeof value === 'number') return 'number';
  if (Array.isArray(value) && value.length > 0 && value.every((item) => typeof item === 'number')) {
    return 'number-list';
  }
  return 'text';
}

function parameterKind(param: Parameter): ParameterKind {
  if (param.type === 'boolean' || param.type === 'number' || param.type === 'number-list') return param.type;
  return valueKind(param.value);
}

function normalizeOptionItem(item: unknown, index: number): NormalizedOption {
  if (item && typeof item === 'object' && !Array.isArray(item)) {
    const record = item as Record<string, unknown>;
    if ('value' in record) {
      const value = record.value;
      return {
        key: `${index}:${JSON.stringify(value)}`,
        label: record.label == null ? optionLabel(value) : String(record.label),
        value,
      };
    }
  }
  return {
    key: `${index}:${JSON.stringify(item)}`,
    label: optionLabel(item),
    value: item,
  };
}

function optionValues(param: Parameter): NormalizedOption[] {
  const explicit = param.options || param.enum;
  if (explicit && explicit.length > 0) return explicit.map(normalizeOptionItem);
  if (typeof param.value === 'string' && param.value.includes('|')) {
    return param.value
      .split('|')
      .map((item) => item.trim())
      .filter(Boolean)
      .map(normalizeOptionItem);
  }
  return [];
}

function optionMatchesValue(option: NormalizedOption, value: unknown): boolean {
  return option.value === value || String(option.value ?? '') === String(value ?? '');
}

function selectedOptionKey(options: NormalizedOption[], value: unknown): string {
  return options.find((option) => optionMatchesValue(option, value))?.key || '';
}

function numberRange(param: Parameter): string {
  if (param.exclusiveMinimum !== undefined) return `> ${param.exclusiveMinimum}`;
  const range = param.range;
  const min =
    Array.isArray(range) ? range[0] :
    typeof range === 'object' && range ? range.minimum ?? range.min :
    param.minimum ?? param.min;
  const max =
    Array.isArray(range) ? range[1] :
    typeof range === 'object' && range ? range.maximum ?? range.max :
    param.maximum ?? param.max;
  if (min !== undefined && max !== undefined) return `${min} to ${max}`;
  if (min !== undefined) return `>= ${min}`;
  if (max !== undefined) return `<= ${max}`;
  return '';
}

function formatEditableValue(value: unknown): string {
  if (Array.isArray(value) || (value && typeof value === 'object')) return JSON.stringify(value);
  return String(value ?? '');
}

function parseEditableValue(previousValue: unknown, nextValue: string): unknown {
  if (Array.isArray(previousValue) || (previousValue && typeof previousValue === 'object')) {
    try {
      return parseParameterJson(nextValue);
    } catch {
      return nextValue;
    }
  }
  return nextValue;
}

export function ParameterPanel({
  title,
  parameters,
  onChange,
  onBulkChange,
  defaultCollapsed = true,
  warnings = [],
  atomInfo,
  aiProjectId,
  loadProjectFolders,
  children,
}: ParameterPanelProps) {
  const panelId = useId();
  const [collapsed, setCollapsed] = useState(defaultCollapsed);
  const [basicCollapsed, setBasicCollapsed] = useState(false);
  const [advancedCollapsed, setAdvancedCollapsed] = useState(defaultCollapsed);
  const [pathError, setPathError] = useState<Record<string, string>>({});
  const [folderParam, setFolderParam] = useState<string | null>(null);
  const [folderParent, setFolderParent] = useState('');
  const [folderEntries, setFolderEntries] = useState<ProjectDataFolder[]>([]);
  const [folderLoading, setFolderLoading] = useState(false);
  const [bulkStatus, setBulkStatus] = useState('');
  const bulkFileInputRef = useRef<HTMLInputElement | null>(null);

  const basicParams = parameters.filter((p) => !p.advanced);
  const advancedParams = parameters.filter((p) => p.advanced);
  const modifiedCount = parameters.filter((p) => p.modified).length;
  const bulkMode = shouldUseBulkParameterIO(parameters);

  const exportTemplate = () => {
    const json = buildParameterDataJson(parameters, atomInfo);
    const blob = new Blob([json], { type: 'application/json;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    const atomId = atomInfo?.atom_id || atomInfo?.operation || title;
    link.href = url;
    link.download = `${atomId.replace(/[^A-Za-z0-9_.-]+/g, '_')}_parameters.json`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    setBulkStatus(`Exported a JSON template containing ${countLabel(parameters.length, 'parameter')}.`);
  };

  const importData = async (file: File | null | undefined) => {
    if (!file) return;
    try {
      const text = await file.text();
      const result = parseParameterData(text, file.name, parameters);
      const entries = Object.entries(result.values);
      if (entries.length === 0) {
        setBulkStatus('The imported file contains no matching parameters.');
        return;
      }
      if (onBulkChange) {
        onBulkChange(result.values);
      } else {
        entries.forEach(([name, value]) => onChange(name, value));
      }
      const ignoredSuffix = result.ignored.length > 0 ? ` Ignored ${countLabel(result.ignored.length, 'unknown parameter')}.` : '';
      setBulkStatus(`Imported ${countLabel(entries.length, 'parameter value')}.${ignoredSuffix}`);
    } catch (error) {
      setBulkStatus(error instanceof Error ? error.message : 'Import failed.');
    }
  };

  const renderParam = (param: Parameter) => {
    const kind = parameterKind(param);
    const options = optionValues(param);
    const currentValue = String(param.value ?? '');
    const canSelect = kind !== 'boolean' && kind !== 'number-list' && options.length > 0;
    const selectedKey = selectedOptionKey(options, param.value);
    const pathParam = isPathParameter(param);
    const id = `${panelId}:${encodeURIComponent(param.name)}`;
    const range = (kind === 'number' || kind === 'number-list') && numberRange(param);
    const { label, hint } = parameterCopy(param.name, param.description, param.unit);
    const description = pathParam && !/relative/i.test(hint)
      ? `${hint} Use a path relative to the project data folder.`.trim() : hint;
    const error = typeof param.value === 'number' && param.exclusiveMinimum !== undefined
      && param.value <= param.exclusiveMinimum ? `Enter a value above ${param.exclusiveMinimum}.` : pathError[param.name];
    const fieldProps = {
      id,
      'aria-invalid': error ? true : undefined,
      'aria-describedby': [
        description && `${id}:hint`, range && `${id}:range`, error && `${id}:error`,
      ].filter(Boolean).join(' ') || undefined,
    };
    const hintText = param.placeholder || (pathParam ? 'relative/path/inside-project' : undefined);
    const placeholder = param.optional ? (hintText ? `Optional · ${hintText}` : 'Optional') : hintText;
    const listInput = param.type.endsWith('-list') || Array.isArray(param.value);
    const emptyList = param.optional && Array.isArray(param.value) && param.value.length === 0;
    const selectOptions = options.map((opt) => ({
      value: opt.key,
      label: param.optional && (opt.value === '' || opt.value == null) ? 'Optional' : opt.label,
    }));

    const updatePathParam = (value: string) => {
      const cleanValue = normalizeRelativePathInput(value);
      if (cleanValue === null) {
        setPathError((current) => ({ ...current, [param.name]: 'Use a project-relative path, not an absolute path.' }));
        return;
      }
      setPathError((current) => {
        const next = { ...current };
        delete next[param.name];
        return next;
      });
      onChange(param.name, cleanValue);
    };

    const openFolderPicker = async () => {
      if (!loadProjectFolders) return;
      setFolderParam(param.name);
      const parent = parentFolder(String(param.value ?? '').replace(/\\/g, '/'));
      setFolderParent(parent);
      setFolderLoading(true);
      try {
        setFolderEntries(await loadProjectFolders(parent));
      } finally {
        setFolderLoading(false);
      }
    };

    const browseTo = async (path: string) => {
      if (!loadProjectFolders) return;
      setFolderParent(path);
      setFolderLoading(true);
      try {
        setFolderEntries(await loadProjectFolders(path));
      } finally {
        setFolderLoading(false);
      }
    };

    return (
      <div key={param.name} className={`param-row ${param.modified ? 'modified' : ''}`}>
        <label className="param-label" htmlFor={id}>
          {label}
          {label !== param.name && <code className="parameter-key">{param.name}</code>}
          {param.modified && <span className="modified-badge">modified</span>}
          {param.source && <span className="param-source" title={`Source: ${param.source}`}>Source: {optionLabel(param.source)}</span>}
        </label>
        <div className="param-control">
          <div className="param-input">
            {kind === 'boolean' ? (
              <input
                {...fieldProps}
                type="checkbox"
                checked={param.value === true}
                onChange={(e) => onChange(param.name, e.target.checked)}
              />
            ) : canSelect ? (
              <SelectMenu
                {...fieldProps}
                aria-label={label === param.name ? label : `${label} (${param.name})`}
                value={selectedKey}
                placeholder={currentValue || placeholder}
                onChange={(value) => {
                  const option = options.find((item) => item.key === value);
                  if (option) onChange(param.name, option.value);
                }}
                options={selectOptions}
              />
            ) : kind === 'number' ? (
              <input
                {...fieldProps}
                type="number"
                min={param.exclusiveMinimum === 0 ? Number.MIN_VALUE : param.minimum}
                max={param.maximum}
                step={param.step ?? 'any'}
                aria-label={param.name}
                value={typeof param.value === 'number' ? param.value : ''}
                placeholder={placeholder}
                onChange={(e) => {
                  const input = e.currentTarget;
                  const next = parseDecimal(input.value);
                  if (next === null && (input.value !== '' || input.validity.badInput)) {
                    input.setCustomValidity('Enter a representable decimal value.');
                    input.reportValidity();
                    return;
                  }
                  input.setCustomValidity('');
                  onChange(param.name, next);
                }}
              />
            ) : (
              <div className={pathParam ? 'path-input-row' : undefined}>
                <input
                  {...fieldProps}
                  type="text"
                  aria-label={param.name}
                  value={emptyList ? '' : formatEditableValue(param.value)}
                  onChange={(e) => {
                    if (pathParam) updatePathParam(e.target.value);
                    else if (param.optional && listInput) {
                      onChange(param.name, e.target.value ? parseEditableValue([], e.target.value) : []);
                    } else onChange(param.name, parseEditableValue(param.value, e.target.value));
                  }}
                  placeholder={placeholder}
                />
                {pathParam && loadProjectFolders && (
                  <button type="button" className="icon-button" onClick={openFolderPicker} title="Browse project folders">
                    <FolderOpen size={14} />
                  </button>
                )}
              </div>
            )}
          </div>
          {description && <span className="param-desc" id={`${id}:hint`}>{description}</span>}
          {error && <span role="alert" className="param-error" id={`${id}:error`}>{error}</span>}
          {pathParam && folderParam === param.name && loadProjectFolders && (
            <div className="param-folder-picker">
              <div className="folder-browser-header">
                <button
                  type="button"
                  className="icon-button"
                  onClick={() => browseTo(parentFolder(folderParent))}
                  disabled={!folderParent || folderLoading}
                  title="Up one folder"
                >
                  <ChevronLeft size={14} />
                </button>
                <code>{folderParent || '/'}</code>
                <button type="button" className="ghost-button compact" onClick={() => setFolderParam(null)}>
                  Close
                </button>
              </div>
              {folderLoading && <span className="param-desc">Loading folders…</span>}
              {!folderLoading && folderEntries.length === 0 && <span className="param-desc">No child folders.</span>}
              <div className="folder-list compact-list">
                {folderEntries.map((folder) => (
                  <button
                    key={folder.path}
                    type="button"
                    className="folder-list-item"
                    onClick={() => browseTo(folder.path)}
                  >
                    <FolderOpen size={13} />
                    <span>{folder.name}</span>
                    <small>{folder.path}</small>
                  </button>
                ))}
              </div>
              <button
                type="button"
                className="ghost-button compact"
                onClick={() => {
                  onChange(param.name, applyFolderSelection(param.value, folderParent));
                  setFolderParam(null);
                }}
              >
                Use this folder
              </button>
            </div>
          )}
          {range && <span className="param-range" id={`${id}:range`}>Range: {range}</span>}
        </div>
      </div>
    );
  };

  const renderGroup = (
    label: string,
    items: Parameter[],
    isCollapsed: boolean,
    setIsCollapsed: (collapsed: boolean) => void
  ) => {
    if (items.length === 0) return null;
    return (
      <section className="param-group">
        <button
          type="button"
          className="param-group-header"
          onClick={() => setIsCollapsed(!isCollapsed)}
          aria-expanded={!isCollapsed}
        >
          <ChevronDown className={`collapse-icon ${isCollapsed ? 'collapsed' : 'expanded'}`} size={14} />
          <h4>{label}</h4>
          <span>{items.length}</span>
        </button>
        {!isCollapsed && <div className="param-group-body">{items.map(renderParam)}</div>}
      </section>
    );
  };

  const renderBulkParameterIO = () => (
    <section className="bulk-param-panel">
      <div className="bulk-param-summary">
        <strong>{countLabel(parameters.length, 'parameter')}</strong>
        <span>Export a JSON template, fill in the parameters externally, then import the completed template.</span>
      </div>
      <div className="bulk-param-actions">
        <button type="button" className="ghost-button compact" onClick={exportTemplate}>
          <Download size={14} />
          <span>Export parameter template</span>
        </button>
        <button type="button" className="ghost-button compact" onClick={() => bulkFileInputRef.current?.click()}>
          <Upload size={14} />
          <span>Import parameter values</span>
        </button>
        <input
          ref={bulkFileInputRef}
          type="file"
          accept=".json,application/json"
          className="hidden-file-input"
          onChange={(event) => {
            void importData(event.currentTarget.files?.[0]);
            event.currentTarget.value = '';
          }}
        />
      </div>
      {modifiedCount > 0 && <span className="bulk-param-note">{countLabel(modifiedCount, 'parameter')} imported or edited manually.</span>}
      {bulkStatus && <span className="bulk-param-note">{bulkStatus}</span>}
    </section>
  );

  return (
    <div className="parameter-panel">
      <div className="panel-header">
        <button
          type="button"
          className="panel-title-button"
          onClick={() => setCollapsed(!collapsed)}
          aria-expanded={!collapsed}
        >
          <ChevronDown className={`collapse-icon ${collapsed ? 'collapsed' : 'expanded'}`} size={15} />
          <h3>{title}</h3>
          {modifiedCount > 0 && <span className="modified-count">{modifiedCount} modified</span>}
        </button>
      </div>

      {aiProjectId && atomInfo?.template_id && onBulkChange && (
        <AtomParameterAssistant key={`${aiProjectId}:${atomInfo.atom_id}:${atomInfo.template_id}`}
          projectId={aiProjectId} templateId={atomInfo.template_id} operation={atomInfo.operation}
          values={Object.fromEntries(parameters.filter((param) => {
            if (isPathParameter(param)) return false;
            return typeof param.value !== 'string' || optionValues(param).some((option) => optionMatchesValue(option, param.value));
          }).map((param) => [param.name, param.value]))}
          onApply={onBulkChange} />
      )}

      {atomInfo && !collapsed && (
        <div className="atom-info-bar">
          {atomInfo.atom_type && <span className="atom-type">{atomInfo.atom_type}</span>}
          {atomInfo.operation && atomInfo.operation !== atomInfo.atom_type && (
            <span className="atom-operation">{atomInfo.operation}</span>
          )}
          {atomInfo.template_id && (
            <span className="atom-template" title="Source template">template: {atomInfo.template_id}</span>
          )}
          {atomInfo.readiness_status && (
            <span className={`atom-readiness ${atomInfo.readiness_status}`}>
              {atomInfo.readiness_status}
            </span>
          )}
          {atomInfo.evidence_refs && atomInfo.evidence_refs.length > 0 && (
            <span className="atom-evidence" title={atomInfo.evidence_refs.join(', ')}>
              evidence: {atomInfo.evidence_refs.length}
            </span>
          )}
          {atomInfo.available_backends && atomInfo.available_backends.length > 0 && (
            <span className="atom-backend">
              backend: {atomInfo.backend_id || 'default'}
            </span>
          )}
        </div>
      )}

      {warnings.length > 0 && (
        <div className="panel-warnings">
          {warnings.map((w, i) => (
            <div key={i} className="warning-badge">{w}</div>
          ))}
        </div>
      )}

      {collapsed && modifiedCount > 0 && (
        <div className="modified-summary">
          {parameters
            .filter((p) => p.modified)
            .map((p) => (
              <span key={p.name} className="modified-param">
                {p.name}: {String(p.value)}
              </span>
            ))}
        </div>
      )}

      {!collapsed && (
        <div className="panel-content">
          {bulkMode ? (
            renderBulkParameterIO()
          ) : (
            <>
              {renderGroup('Basic parameters', basicParams, basicCollapsed, setBasicCollapsed)}
              {renderGroup('Advanced parameters', advancedParams, advancedCollapsed, setAdvancedCollapsed)}
            </>
          )}
          {children}
        </div>
      )}
    </div>
  );
}
