import { countLabel } from '../../utils/wording';
import { useEffect, useId, useRef, useState } from 'react';
import { formatApiError, getTaskPreviewTimeline } from '../../api/client';
import type { PreviewPoint, PreviewTimelineItem, PreviewTimelinePage } from '../../api/generated';
import './guidedPreviewTimeline.css';

type WindowRequest = Parameters<typeof getTaskPreviewTimeline>[2];
const OVERVIEW: WindowRequest = { start_s: 0, offset: 0 };
const CHART_HEIGHT = 265;
const TRACKS = [
  { label: 'Modeled events', kinds: ['modeled_event'], y: 28 },
  { label: 'Excluded events', kinds: ['excluded_event'], y: 57 },
  { label: 'Signal intervals', kinds: ['missing', 'bad'], y: 86 },
];
const COLOR = {
  modeled_event: '#096d64', excluded_event: '#a9540e', missing: '#64748b', bad: '#a14430',
  hbo: '#ad304d', hbr: '#2562a0', ink: '#26354d', grid: '#dbe3ec',
};
const REASONS: Record<string, string> = {
  include_flag: 'BIDS include flag', excluded_condition: 'Excluded condition in this Flow',
  missing_condition: 'Missing condition label', outside_recording: 'Outside the recording',
  acquisition_gap: 'Acquisition gap marked in the recording', bad_annotation: 'Bad segment marked in the recording',
  nonfinite_glm_input: 'Non-finite GLM input in at least one channel',
};

const numberLabel = new Intl.NumberFormat('en', { maximumSignificantDigits: 4 });
const signalLabel = new Intl.NumberFormat('en', { notation: 'scientific', maximumSignificantDigits: 3 });
const ordinarySignalLabel = new Intl.NumberFormat('en', { maximumSignificantDigits: 3 });
const intervalLabel = (start: number | null, end: number | null) => (
  start == null || end == null ? 'Time unavailable' : start === end ? `${start} s` : `${start}–${end} s`
);

function TimelineChart({ page, selected, onSelect }: {
  page: PreviewTimelinePage; selected: PreviewTimelineItem | undefined; onSelect: (index: number) => void;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const xRange = (width: number) => [width < 480 ? 86 : 111, width - 18] as const;
  useEffect(() => {
    const element = canvas.current;
    const ctx = element?.getContext('2d');
    if (!element || !ctx) return;
    const draw = () => {
      const width = element.clientWidth;
      if (width < 130) return;
      const scale = Math.max(1, window.devicePixelRatio || 1);
      element.width = Math.round(width * scale);
      element.height = Math.round(CHART_HEIGHT * scale);
      ctx.scale(scale, scale);
      const [left, right] = xRange(width);
      const span = page.end_s - page.start_s;
      const x = (time: number) => left + (time - page.start_s) / span * (right - left);
      ctx.font = `${width < 480 ? 10 : 11}px system-ui`;
      ctx.textBaseline = 'middle';
      ctx.fillStyle = COLOR.ink;
      ctx.textAlign = 'right';
      for (const track of TRACKS) ctx.fillText(track.label, left - 7, track.y);

      const tickCount = width < 480 ? 3 : 6;
      for (let i = 0; i <= tickCount; i++) {
        const t = page.start_s + i * span / tickCount;
        const position = x(t);
        ctx.strokeStyle = COLOR.grid;
        ctx.beginPath();
        ctx.moveTo(position, 14);
        ctx.lineTo(position, 233);
        ctx.stroke();
        ctx.fillStyle = COLOR.ink;
        ctx.textAlign = i === 0 ? 'left' : i === tickCount ? 'right' : 'center';
        ctx.fillText(`${numberLabel.format(t)} s`, position, 248);
      }

      ctx.save();
      ctx.beginPath();
      ctx.rect(left, 12, right - left + 1, 222);
      ctx.clip();
      for (const item of page.items) {
        if (item.start_s == null || item.end_s == null) continue;
        const track = TRACKS.find((lane) => lane.kinds.includes(item.kind));
        if (!track) continue;
        const start = Math.min(right - 2, x(item.start_s));
        const length = Math.max(3, x(item.end_s) - start);
        const height = item.kind === 'missing' ? 8 : 13;
        ctx.fillStyle = COLOR[item.kind];
        ctx.globalAlpha = item === selected ? 1 : 0.72;
        ctx.fillRect(start, track.y - height / 2, length, height);
        if (item.kind === 'missing') {
          ctx.globalAlpha = 0.11;
          ctx.fillRect(start, 103, length, 131);
        }
      }
      ctx.globalAlpha = 1;
      if (selected?.start_s != null && selected.end_s != null) {
        const track = TRACKS.find((lane) => lane.kinds.includes(selected.kind));
        if (track) {
          const start = Math.min(right - 2, x(selected.start_s));
          ctx.strokeStyle = COLOR.ink;
          ctx.strokeRect(start - 1, track.y - 9, Math.max(5, x(selected.end_s) - start + 2), 18);
        }
      }

      const values = [...page.hbo, ...page.hbr].map((point) => point.value);
      if (values.length) {
        let min = Math.min(...values);
        let max = Math.max(...values);
        const padding = (max - min || Math.max(Math.abs(min), 1)) * 0.12;
        min -= padding;
        max += padding;
        const y = (value: number) => 230 - (value - min) / (max - min) * 116;
        const trace = (points: PreviewPoint[], color: string) => {
          ctx.strokeStyle = color;
          ctx.lineWidth = 1.4;
          ctx.beginPath();
          points.forEach((point, index) => {
            const px = x(point.sample / page.metadata.sfreq);
            const py = y(point.value);
            if (index && point.connected) ctx.lineTo(px, py);
            else {
              ctx.moveTo(px, py);
              ctx.lineTo(px + 0.6, py);
            }
          });
          ctx.stroke();
        };
        trace(page.hbo, COLOR.hbo);
        trace(page.hbr, COLOR.hbr);
        ctx.restore();
        ctx.fillStyle = COLOR.ink;
        ctx.textAlign = 'right';
        for (const value of [min, (min + max) / 2, max]) {
          const label = Math.abs(value) < 0.01 && value !== 0 ? signalLabel : ordinarySignalLabel;
          ctx.fillText(label.format(value), left - 8, y(value));
        }
      } else {
        ctx.restore();
        ctx.fillStyle = COLOR.ink;
        ctx.textAlign = 'left';
        ctx.fillText('No representative HbO/HbR samples in this window', left + 5, 151, right - left - 10);
      }
    };
    const observer = new ResizeObserver(draw);
    observer.observe(element);
    draw();
    return () => observer.disconnect();
  }, [page, selected]);

  return (
    <canvas ref={canvas} className="preview-timeline-chart" height={CHART_HEIGHT} role="img"
      aria-label="Time-aligned modeled and excluded events, signal intervals, and HbO and HbR traces"
      onClick={(event) => {
        const bounds = event.currentTarget.getBoundingClientRect();
        const [left, right] = xRange(bounds.width);
        const plotX = event.clientX - bounds.left;
        const plotY = event.clientY - bounds.top;
        const track = TRACKS.find((lane) => Math.abs(lane.y - plotY) <= 10);
        if (!track || plotX < left || plotX > right) return;
        const span = page.end_s - page.start_s;
        const time = page.start_s + (plotX - left) / (right - left) * span;
        const tolerance = span * 5 / (right - left);
        const index = page.items.findIndex((item) => track.kinds.includes(item.kind)
          && item.start_s != null && item.end_s != null
          && item.start_s - tolerance <= time && item.end_s + tolerance >= time);
        if (index >= 0) onSelect(index);
      }} />
  );
}

export function GuidedPreviewTimeline({ projectId, attemptId, recordId }: {
  projectId: string; attemptId: string; recordId: string;
}) {
  const heading = useId();
  const [request, setRequest] = useState<WindowRequest>(OVERVIEW);
  const [page, setPage] = useState<PreviewTimelinePage>();
  const [displayedOffset, setDisplayedOffset] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [selection, setSelection] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    getTaskPreviewTimeline(projectId, attemptId, request, controller.signal).then((received) => {
      if (controller.signal.aborted) return;
      if (received.metadata.record_id !== recordId) throw new Error('The timeline belongs to a different recording.');
      setPage(received);
      setDisplayedOffset(request.offset);
      setSelection(0);
    }).catch((failure) => {
      if (!controller.signal.aborted) setError(formatApiError(failure));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [projectId, attemptId, recordId, request]);

  const setWindow = (spanScale: number, pan = 0) => {
    if (!page) return;
    const { duration_s, sfreq } = page.metadata;
    const span = page.end_s - page.start_s;
    const width = Math.min(duration_s, Math.max(2 / sfreq, span * spanScale));
    const center = (page.start_s + page.end_s) / 2 + span * pan;
    const start = Math.max(0, Math.min(duration_s - width, center - width / 2));
    setRequest({ start_s: start, end_s: Math.min(duration_s, start + width), offset: 0 });
  };
  const selected = page?.items[selection];
  const stepItem = (step: number) => setSelection((index) => (
    Math.max(0, Math.min((page?.items.length ?? 0) - 1, index + step))
  ));
  const goToPage = (offset: number) => {
    if (page) setRequest({ start_s: page.start_s, end_s: page.end_s, offset });
  };

  return (
    <section className="preview-timeline" aria-labelledby={heading}>
      <div className="preview-timeline-header">
        <h3 id={heading}>Recording timeline</h3>
        {page && <div className="preview-timeline-controls" aria-label="Timeline view controls">
          <button type="button" className="ghost-button compact" onClick={() => setWindow(1, -0.7)} disabled={loading || page.start_s === 0}>Pan earlier</button>
          <button type="button" className="ghost-button compact" onClick={() => setWindow(0.5)}
            disabled={loading || page.end_s - page.start_s <= 2 / page.metadata.sfreq}>Zoom in</button>
          <button type="button" className="ghost-button compact" onClick={() => setWindow(2)}
            disabled={loading || page.end_s - page.start_s >= page.metadata.duration_s}>Zoom out</button>
          <button type="button" className="ghost-button compact" onClick={() => setWindow(1, 0.7)}
            disabled={loading || page.end_s >= page.metadata.duration_s}>Pan later</button>
          <button type="button" className="ghost-button compact" onClick={() => setRequest({ ...OVERVIEW })} disabled={loading}>Reset view</button>
        </div>}
      </div>
      {loading && <p role="status">Loading timeline…</p>}
      {error && <p role="alert">{error} <button type="button" className="ghost-button compact" onClick={() => setRequest({ ...request })}>Retry</button></p>}
      {page && <>
        <p className="preview-timeline-meta">
          {page.metadata.channel ? `${page.metadata.channel} · GLM input · ${page.metadata.signal_unit}` : 'Representative HbO/HbR pair unavailable'}
          {' · '}Representative-pair QC {page.metadata.qc.representative_status}
          {page.metadata.qc.glm_excluded_channels > 0 && ` · ${countLabel(page.metadata.qc.glm_excluded_channels, 'channel')} excluded from GLM`}
        </p>
        <TimelineChart page={page} selected={selected} onSelect={setSelection} />
        <ul className="preview-timeline-legend" aria-label="Timeline legend">
          <li><span data-key="modeled_event" />Modeled event</li>
          <li><span data-key="excluded_event" />Excluded event</li>
          <li><span data-key="missing" />Missing signal</li>
          <li><span data-key="bad" />Bad segment</li>
          <li><span data-key="hbo" />HbO</li>
          <li><span data-key="hbr" />HbR</li>
        </ul>
        <div className="preview-timeline-inspector" role="group" aria-label="Timeline item details"
          onKeyDown={(event) => {
            if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
              event.preventDefault();
              stepItem(event.key === 'ArrowLeft' ? -1 : 1);
            }
          }}>
          {selected ? <>
            <div className="preview-timeline-controls">
              <button type="button" className="ghost-button compact" disabled={selection === 0} onClick={() => stepItem(-1)}>Previous item</button>
              <span>{displayedOffset + selection + 1} of {displayedOffset + page.items.length}{page.next_offset != null ? '+' : ''}</span>
              <button type="button" className="ghost-button compact" disabled={selection >= page.items.length - 1} onClick={() => stepItem(1)}>Next item</button>
            </div>
            <div aria-live="polite">
              <strong>{selected.condition || (selected.kind === 'missing' ? 'Missing signal' : selected.kind === 'bad' ? 'Bad segment' : 'Unlabeled event')}</strong>
              {selected.source_row != null && <span> · Source row {selected.source_row}</span>}
              {selected.kind === 'modeled_event' ? <p>
                Modeled {intervalLabel(selected.start_s, selected.end_s)} · Samples [{selected.start_sample}, {selected.end_sample})
              </p> : <p>{REASONS[selected.reason ?? ''] ?? 'Excluded event'} · {intervalLabel(selected.start_s, selected.end_s)}</p>}
              {selected.source_row != null && <p>
                Original onset {selected.onset_s == null ? 'unavailable' : `${selected.onset_s} s`} · Duration {selected.duration_s == null ? 'unavailable' : `${selected.duration_s} s`}
              </p>}
            </div>
          </> : <p>No events or signal intervals in this time window.</p>}
          {(page.previous_offset != null || page.next_offset != null) && <div className="preview-timeline-controls">
            <button type="button" className="ghost-button compact" disabled={loading || page.previous_offset == null}
              onClick={() => page.previous_offset != null && goToPage(page.previous_offset)}>Previous page</button>
            <button type="button" className="ghost-button compact" disabled={loading || page.next_offset == null}
              onClick={() => page.next_offset != null && goToPage(page.next_offset)}>Next page</button>
          </div>}
        </div>
      </>}
    </section>
  );
}
