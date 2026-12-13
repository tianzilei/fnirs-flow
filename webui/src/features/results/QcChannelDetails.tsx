import { useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';
import { ResultValue } from './ResultValue';

export function QcChannelDetails({ row }: { row: Record<string, unknown> }) {
  const [open, setOpen] = useState(false);
  const sci: unknown[] = Array.isArray(row.sci_values) ? row.sci_values : [];
  const mask: unknown[] = Array.isArray(row.bad_channel_mask) ? row.bad_channel_mask : [];
  const count = Math.max(sci.length, mask.length);
  if (!count) return <span className="muted">—</span>;

  const file = String(row.__file);
  const flagged = mask.filter(value => value === true).length;
  const channels = `${count} ${count === 1 ? 'channel' : 'channels'}`;
  return (
    <>
      <button type="button" className="ghost-button compact" aria-haspopup="dialog"
        aria-label={`View ${channels} for ${file}`}
        onClick={(event) => {
          event.currentTarget.focus({ preventScroll: true });
          setOpen(true);
        }}>
        View {channels}
      </button>
      {mask.length > 0 && <span className="muted-cell">{flagged} flagged</span>}
      {open && createPortal(
        <QcChannelDialog file={file} sci={sci} mask={mask} count={count} flagged={flagged} close={() => setOpen(false)} />,
        document.body,
      )}
    </>
  );
}

function QcChannelDialog({ file, sci, mask, count, flagged, close }: {
  file: string;
  sci: unknown[];
  mask: unknown[];
  count: number;
  flagged: number;
  close: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const scroll = useRef<HTMLDivElement>(null);
  const [flaggedOnly, setFlaggedOnly] = useState(false);
  useLayoutEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);

  // Match channel_idx in the saved QC TSV, even when filtering or when a value is missing.
  const indices = Array.from({ length: count }, (_, index) => index)
    .filter(index => !flaggedOnly || mask[index] === true);
  return (
    <dialog ref={dialog} className="qc-channel-dialog" aria-labelledby="qc-channel-title" aria-describedby="qc-channel-file"
      onCancel={(event) => { event.preventDefault(); close(); }}>
      <header>
        <h2 id="qc-channel-title">Channel QC</h2>
        <button type="button" className="icon-button compact" aria-label="Close channel QC" onClick={close}>
          <X size={17} aria-hidden="true" />
        </button>
      </header>
      <p id="qc-channel-file">{file}</p>
      <div className="qc-channel-tools">
        <span role="status">
          Showing {indices.length} of {count} {count === 1 ? 'channel' : 'channels'}{mask.length > 0 && ` · ${flagged} flagged`}
        </span>
        {mask.length > 0 && (
          <label>
            <input type="checkbox" checked={flaggedOnly} disabled={!flagged}
              onChange={(event) => {
                const checked = event.currentTarget.checked;
                // Keep the checkbox in place even if only a few channels are flagged.
                const element = dialog.current!;
                element.style.height = checked ? `${element.getBoundingClientRect().height}px` : '';
                setFlaggedOnly(checked);
                scroll.current?.scrollTo(0, 0);
              }} />
            Flagged only
          </label>
        )}
      </div>
      <div ref={scroll} className="qc-channel-scroll" role="region" aria-label="Channel QC values" tabIndex={0}>
        <table aria-label="Channel QC values">
          <thead>
            <tr>
              <th scope="col">Channel index</th>
              <th scope="col">sci_values</th>
              <th scope="col">bad_channel_mask</th>
            </tr>
          </thead>
          <tbody>
            {indices.map(index => (
              <tr key={index} data-flagged={mask[index] === true}>
                <th scope="row">{index}</th>
                <td><ResultValue field="sci_values" value={sci[index] ?? '—'} /></td>
                <td>{mask[index] == null ? '—' : String(mask[index])}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </dialog>
  );
}
