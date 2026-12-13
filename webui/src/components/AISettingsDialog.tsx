import { useEffect, useRef, useState, type FormEvent } from 'react';
import { CheckCircle2, Download, FileUp, Loader2, Plug, Settings, X } from 'lucide-react';
import {
  formatApiError, getAIProviderCatalog, importAIProviderFile, testAIEndpoint,
  type AIEndpointTestResult, type AIProviderCatalog,
} from '../api/client';
import { useAISettings, type AISettings } from '../features/ai/settings';
import { SelectMenu } from './SelectMenu';

const EXAMPLE_CONFIG = JSON.stringify({
  providers: [
    {
      id: 'provider-a',
      name: 'Provider A',
      endpoint: 'https://provider-a.example/v1',
      api_key: 'YOUR_FIRST_API_KEY',
      temperature: 0.1,
      timeout_seconds: 120,
      models: ['standard-model', { id: 'advanced-model', max_tokens: 16000 }],
    },
    {
      id: 'provider-b',
      name: 'Provider B',
      endpoint: 'https://provider-b.example/v1/chat/completions',
      api_key: 'YOUR_SECOND_API_KEY',
      models: ['another-model'],
    },
  ],
}, null, 2);

export function AISettingsDialog({ onClose }: { onClose: () => void }) {
  const saved = useAISettings((state) => state.settings);
  const save = useAISettings((state) => state.save);
  const [selection, setSelection] = useState(saved);
  const [catalog, setCatalog] = useState<AIProviderCatalog>({ providers: [] });
  const [loading, setLoading] = useState(true);
  const [catalogError, setCatalogError] = useState('');
  const [importing, setImporting] = useState(false);
  const [stagedFile, setStagedFile] = useState<File | null>(null);
  const [saving, setSaving] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [result, setResult] = useState<AIEndpointTestResult | null>(null);
  const [testError, setTestError] = useState('');
  const [testing, setTesting] = useState(false);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const pending = useRef<AbortController | null>(null);
  const busy = loading || importing || testing || saving;
  const provider = selection.mode === 'openai-compatible'
    ? catalog.providers.find((entry) => entry.id === selection.provider_id)
    : undefined;
  const model = selection.mode === 'openai-compatible'
    ? provider?.models.find((entry) => entry.id === selection.model)
    : undefined;
  const selectionMissing = !loading && selection.mode === 'openai-compatible' && (!provider || !model);

  useEffect(() => {
    const dialog = dialogRef.current;
    dialog?.showModal();
    const controller = new AbortController();
    getAIProviderCatalog(controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setCatalog(data);
      })
      .catch((error) => {
        if (!controller.signal.aborted) setCatalogError(formatApiError(error));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => {
      dialog?.close();
      controller.abort();
      pending.current?.abort();
    };
  }, []);

  function choose(settings: AISettings) {
    setSelection(settings);
    setResult(null);
    setTestError('');
  }

  function downloadTemplate() {
    const link = document.createElement('a');
    const blob = new Blob([EXAMPLE_CONFIG, '\n'], { type: 'application/json' });
    link.href = URL.createObjectURL(blob);
    link.download = 'fnirs-flow-providers.template.json';
    dialogRef.current?.append(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(link.href), 0);
  }

  function modelValue(providerId: string, modelId: string) {
    return JSON.stringify([providerId, modelId]);
  }

  function chooseModel(value: string) {
    if (!value) {
      choose({ mode: 'template' });
      return;
    }
    const [providerId, modelId] = JSON.parse(value) as [string, string];
    choose({ mode: 'openai-compatible', provider_id: providerId, model: modelId });
  }

  async function importFile(files: FileList | null) {
    if (busy || !files?.length) return;
    setCatalogError('');
    if (files.length !== 1) {
      setCatalogError('Choose one JSON file containing all providers.');
      return;
    }
    const file = files[0];
    const controller = new AbortController();
    pending.current = controller;
    setImporting(true);
    setResult(null);
    setTestError('');
    try {
      const imported = await importAIProviderFile(file, controller.signal, true);
      if (controller.signal.aborted) return;
      setCatalog(imported);
      setStagedFile(file);
      const firstProvider = imported.providers[0];
      const firstModel = firstProvider?.models[0];
      if (firstProvider && firstModel) {
        choose({ mode: 'openai-compatible', provider_id: firstProvider.id, model: firstModel.id });
      }
    } catch (error) {
      if (!controller.signal.aborted) setCatalogError(formatApiError(error));
    } finally {
      if (!controller.signal.aborted) setImporting(false);
    }
  }

  async function handleTest() {
    if (!provider || !model || busy || stagedFile) return;
    const controller = new AbortController();
    pending.current = controller;
    setTesting(true);
    setResult(null);
    setTestError('');
    try {
      const response = await testAIEndpoint({ provider_id: provider.id, model: model.id }, controller.signal);
      if (!controller.signal.aborted) setResult(response);
    } catch (error) {
      if (!controller.signal.aborted) setTestError(formatApiError(error));
    } finally {
      if (!controller.signal.aborted) setTesting(false);
    }
  }

  async function handleSave(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || selectionMissing) return;
    setCatalogError('');
    setSaving(true);
    const controller = new AbortController();
    pending.current = controller;
    try {
      if (stagedFile) await importAIProviderFile(stagedFile, controller.signal);
      if (!controller.signal.aborted) {
        save(selection);
        onClose();
      }
    } catch (error) {
      if (!controller.signal.aborted) setCatalogError(formatApiError(error));
    } finally {
      if (!controller.signal.aborted) setSaving(false);
    }
  }

  return (
    <dialog
      ref={dialogRef}
      className="ai-settings-dialog"
      aria-labelledby="ai-settings-title"
      onCancel={(event) => {
        if (event.target !== event.currentTarget) return;
        event.preventDefault();
        if (!saving) onClose();
      }}
    >
      <form onSubmit={handleSave}>
        <header className="ai-settings-heading">
          <Settings size={20} aria-hidden="true" />
          <h2 id="ai-settings-title">AI Settings</h2>
          <button type="button" className="icon-button" onClick={onClose} disabled={importing || saving}
            aria-label="Close AI Settings" title="Close AI Settings">
            <X size={16} aria-hidden="true" />
          </button>
        </header>
        <div className="ai-settings-body">
          <div
            className={`ai-provider-dropzone${dragging ? ' dragging' : ''}`}
            onDragOver={(event) => { event.preventDefault(); if (!busy) setDragging(true); }}
            onDragLeave={() => setDragging(false)}
            onDrop={(event) => {
              event.preventDefault();
              setDragging(false);
              void importFile(event.dataTransfer.files);
            }}
          >
            <FileUp size={24} aria-hidden="true" />
            <div>
              <h3>Provider JSON</h3>
              <p>Choose or drop a JSON file to preview its providers.</p>
            </div>
            <input
              ref={fileInput}
              type="file"
              accept=".json,application/json"
              aria-label="AI provider JSON file"
              hidden
              onChange={(event) => {
                void importFile(event.currentTarget.files);
                event.currentTarget.value = '';
              }}
            />
            <div className="ai-provider-file-actions">
              <button type="button" className="ghost-button" disabled={busy} onClick={() => fileInput.current?.click()}>
                {importing ? 'Importing…' : 'Choose JSON'}
              </button>
              <button type="button" className="ghost-button" onClick={downloadTemplate}>
                <Download size={15} aria-hidden="true" /> Download template
              </button>
            </div>
          </div>

          {catalogError && <p className="ai-settings-alert" role="alert">{catalogError}</p>}
          {stagedFile && <p className="ai-settings-imported" role="status"><strong>Ready to save {stagedFile.name}</strong> Saving replaces the server’s entire provider list.</p>}

          <label className="ai-model-select">
            <span>Model</span>
            <SelectMenu
              aria-label="Model"
              value={provider && model ? modelValue(provider.id, model.id) : selectionMissing ? 'unavailable' : ''}
              disabled={busy}
              onChange={chooseModel}
              options={[
                ...(selectionMissing ? [{ value: 'unavailable', label: 'Previously selected model is unavailable', disabled: true }] : []),
                { value: '', label: 'Local template' },
                ...catalog.providers.map((entry) => ({
                  label: entry.name,
                  identifier: entry.id !== entry.name ? entry.id : undefined,
                  options: entry.models.map((option) => ({ value: modelValue(entry.id, option.id), label: option.name })),
                })),
              ]}
            />
          </label>

          {provider && model && (
            <>
              <div className="ai-provider-target">
                <div><strong>Provider</strong><span>{provider.name}</span></div>
                <div><strong>Endpoint</strong><code>{provider.endpoint}</code></div>
                <div><strong>Model ID</strong><code>{model.id}</code></div>
                <p>Temperature {model.temperature} · Max tokens {model.max_tokens} · Timeout {model.timeout_seconds} s</p>
              </div>
              <section className="ai-endpoint-test" aria-label="Endpoint test">
                <div>
                  <strong>Endpoint test</strong>
                  <p>{stagedFile ? 'Save settings before testing the imported provider.'
                    : 'Sends one short request with the selected model and no project data.'}</p>
                </div>
                <button type="button" className="ghost-button" onClick={handleTest} disabled={busy || Boolean(stagedFile)}>
                  {testing ? <Loader2 size={16} className="spin" aria-hidden="true" /> : <Plug size={16} aria-hidden="true" />}
                  {testing ? 'Testing…' : 'Test endpoint'}
                </button>
                {result && (
                  <p className="ai-settings-success" role="status">
                    <CheckCircle2 size={16} aria-hidden="true" />
                    <span><strong>Endpoint connected</strong> · {result.model} · {result.latency_ms} ms</span>
                  </p>
                )}
                {testError && <p className="ai-settings-alert" role="alert">{testError}</p>}
              </section>
            </>
          )}
        </div>
        <footer className="ai-settings-footer">
          <button type="button" className="ghost-button" onClick={onClose} disabled={saving}>Cancel</button>
          <button type="submit" className="primary-button" disabled={busy || selectionMissing}>Save settings</button>
        </footer>
      </form>
    </dialog>
  );
}
