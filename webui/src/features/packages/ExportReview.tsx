import { useLayoutEffect, useRef, useState } from 'react';
import { FileText } from 'lucide-react';
import type { ExportPreview } from '../../api/client';
import { OperatorSignatureField } from '../../components/OperatorSignatureField';
import '../../styles/packages.css';

export function ArchiveNotice({ preview }: { preview: ExportPreview }) {
  switch (preview.archive_action) {
    case 'archive':
      return <p>After ZIP verification, the run files will move to a separate local archive. Keep it with the project to view this run later.</p>;
    case 'already_archived':
      return <p>This run is already archived. The existing archive and signature will be kept.</p>;
    default:
      return null;
  }
}

export function ExportReview({ preview, busy, onCancel, onConfirm }: {
  preview: ExportPreview;
  busy: boolean;
  onCancel: () => void;
  onConfirm: (name: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [signature, setSignature] = useState('');
  const needsSignature = preview.archive_action === 'archive';
  useLayoutEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);
  return (
    <dialog ref={dialog} className="export-review" aria-labelledby="export-review-title"
      aria-describedby="export-review-scope" onCancel={event => { event.preventDefault(); if (!busy) onCancel(); }}>
      <header>
        <h2 id="export-review-title">Review ZIP contents</h2>
        <p id="export-review-scope">{fileCount(preview.contents)} · {preview.run_id || 'Current project plan'}</p>
      </header>
      <div className="export-review-body">
        <PackageFiles files={preview.contents} />
        <p>Raw recordings stay on this computer. Check the files for sensitive information before sharing.</p>
        <ArchiveNotice preview={preview} />
        {needsSignature && <OperatorSignatureField purpose="archive" value={signature} disabled={busy} onChange={setSignature} />}
      </div>
      <footer className="page-actions">
        <button className="ghost-button" type="button" disabled={busy} onClick={onCancel}>Cancel</button>
        <button type="button" className="primary-button" disabled={busy || (needsSignature && !signature.trim())}
          onClick={() => onConfirm(signature)}>
          {busy ? 'Creating ZIP…' : 'Confirm & Create ZIP'}
        </button>
      </footer>
    </dialog>
  );
}

export function fileCount(files: string[]) {
  return `${files.length} ${files.length === 1 ? 'file' : 'files'}`;
}

export function PackageFiles({ files }: { files: string[] }) {
  return (
    <div className="package-file-scroll" role="region" aria-label="ZIP file list" tabIndex={0}>
      <ul className="package-file-list" role="list">
        {files.map(file => (
          <li key={file}>
            <FileText size={16} aria-hidden="true" />
            <code>{file}</code>
          </li>
        ))}
      </ul>
    </div>
  );
}
