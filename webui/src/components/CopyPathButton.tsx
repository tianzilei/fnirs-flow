import { useEffect, useState } from 'react';
import { Check, Copy } from 'lucide-react';
import { useStore } from '../store';

export function CopyPathButton({ path, label = 'Copy portable URI' }: { path: string; label?: string }) {
  const [copiedPath, setCopiedPath] = useState<string | null>(null);
  const copied = copiedPath === path;

  useEffect(() => {
    if (copiedPath === null) return;
    const timer = window.setTimeout(() => setCopiedPath(null), 2000);
    return () => window.clearTimeout(timer);
  }, [copiedPath]);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(path);
      setCopiedPath(path);
    } catch {
      setCopiedPath(null);
      useStore.setState({ error: {
        message: 'Could not copy the path.',
        detail: 'Select the path text to copy it manually.',
      } });
    }
  };

  return (
    <span className="copy-path-control">
      <button type="button" className="icon-button compact" data-copied={copied}
        aria-label={label} title={copied ? 'Copied' : label} onClick={copy}>
        {copied ? <Check size={16} aria-hidden="true" /> : <Copy size={16} aria-hidden="true" />}
      </button>
      <span className="visually-hidden" role="status">{copied ? 'Copied to clipboard.' : ''}</span>
    </span>
  );
}
