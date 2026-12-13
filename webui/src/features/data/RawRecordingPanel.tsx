import { ArrowLeft, ArrowRight, ZoomIn, ZoomOut } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  clusterRecordingChannels, formatApiError, getRecordingTimeline, listRawRecordings, listRecordingAnnotations,
} from '../../api/client';
import type { RecordingAnnotation, RecordingChannel, RecordingChannelClusters, RecordingTimeline } from '../../api/generated';
import { useAsyncResource } from '../../utils/useAsyncResource';
import { newAnnotation, RecordingAnnotations } from './RecordingAnnotations';
import './rawRecording.css';

const HEIGHT = 240;
const MAX_CONCURRENT_TRACE_READS = 4;
const NO_ANNOTATIONS: RecordingAnnotation[] = [];
const format = new Intl.NumberFormat('en', { maximumSignificantDigits: 5 });
const timeLabel = new Intl.NumberFormat('en', { maximumFractionDigits: 4 });
const inputTimeLabel = new Intl.NumberFormat('en', { useGrouping: false, maximumFractionDigits: 12 });
const formatValue = new Intl.NumberFormat('en', { notation: 'engineering', maximumSignificantDigits: 5 });
const axisLabel = (value: number) => value.toExponential(2);
const TRACE_KIND: Record<string, string> = {
  RawIntensity: 'Intensity', HaemoglobinData: 'Haemoglobin', OpticalDensity: 'Optical density',
};

function RawTrace({ page, name, unit, annotations, onMark }: {
  page: RecordingTimeline; name: string; unit: string; annotations: RecordingAnnotation[]; onMark: (time: number) => void;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const element = canvas.current;
    const ctx = element?.getContext('2d');
    if (!element || !ctx) return;
    const draw = () => {
      const width = element.clientWidth;
      if (width < 160) return;
      const factor = window.devicePixelRatio || 1;
      element.width = width * factor;
      element.height = HEIGHT * factor;
      ctx.scale(factor, factor);
      const left = 79;
      const right = width - 16;
      const top = 29;
      const bottom = HEIGHT - 35;
      const span = page.end_s - page.start_s;
      const values = page.points.map(point => point.value);
      const max = Math.max(...values);
      const min = Math.min(...values);
      const padding = (max - min || Math.max(Math.abs(min), 0.000001)) * 0.08;
      const y = (value: number) => bottom - (value - min + padding) / (max - min + 2 * padding) * (bottom - top);
      const x = (time: number) => left + (time - page.start_s) / span * (right - left);

      ctx.font = '11px system-ui';
      ctx.fillStyle = '#26354d';
      ctx.strokeStyle = '#d9e3eb';
      ctx.textBaseline = 'middle';
      ctx.beginPath();
      const ticks = width < 520 ? 3 : 5;
      const times = Array.from({ length: ticks + 1 }, (_, tick) => page.start_s + tick / ticks * span);
      const timeDecimals = Math.min(12, Math.max(2, Math.ceil(Math.log10(ticks / span))));
      const timeTick = new Intl.NumberFormat('en', {
        minimumFractionDigits: timeDecimals,
        maximumFractionDigits: timeDecimals,
      });
      const relativeTimes = new Set(times.map(time => timeTick.format(time))).size !== times.length;
      times.forEach((time, tick) => {
        const position = x(time);
        ctx.moveTo(position, top);
        ctx.lineTo(position, bottom);
        ctx.textAlign = tick === 0 ? 'left' : tick === ticks ? 'right' : 'center';
        ctx.fillText(`${timeTick.format(relativeTimes ? time - page.start_s : time)} s`, position, bottom + 17);
      });
      if (values.length) {
        ctx.textAlign = 'right';
        const levels = min === max ? [min] : [min, (max + min) / 2, max];
        const relativeLevels = new Set(levels.map(axisLabel)).size !== levels.length;
        for (const value of levels) {
          const position = y(value);
          ctx.moveTo(left, position);
          ctx.lineTo(right, position);
          ctx.fillText(axisLabel(relativeLevels ? value - min : value), left - 7, position);
        }
        ctx.textAlign = 'left';
        const offsets = [relativeTimes && 'Time relative to window start', relativeLevels && `Value relative to ${axisLabel(min)} ${unit}`]
          .filter(Boolean).join(' · ');
        if (offsets) ctx.fillText(offsets, left, 13, right - left);
      }
      ctx.stroke();
      ctx.strokeStyle = '#126867';
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      page.points.forEach((point, index) => {
        const px = x(point.sample / page.sampling_hz);
        const py = y(point.value);
        if (index && point.connected) ctx.lineTo(px, py);
        else {
          ctx.moveTo(px, py);
          ctx.lineTo(px + 0.8, py);
        }
      });
      ctx.stroke();
      ctx.strokeStyle = '#94540c';
      ctx.fillStyle = '#94540c';
      ctx.setLineDash([4, 3]);
      annotations.forEach(annotation => {
        if (annotation.time_s < page.start_s || annotation.time_s > page.end_s) return;
        const position = x(annotation.time_s);
        ctx.beginPath();
        ctx.moveTo(position, top);
        ctx.lineTo(position, bottom);
        ctx.stroke();
        ctx.fillRect(position - 3, top, 6, 6);
      });
      ctx.setLineDash([]);
    };
    let nearby = false;
    const resize = new ResizeObserver(() => { if (nearby) draw(); });
    const visibility = new IntersectionObserver(([entry]) => {
      nearby = entry.isIntersecting;
      if (nearby) draw();
    }, { rootMargin: '240px 0px' });
    resize.observe(element);
    visibility.observe(element);
    return () => {
      resize.disconnect();
      visibility.disconnect();
    };
  }, [annotations, page, unit]);
  return <canvas ref={canvas} height={HEIGHT} role="img" aria-label={`Signal trace for ${name}${unit ? `, ${unit}` : ''}`}
    onClick={event => {
      const bounds = event.currentTarget.getBoundingClientRect();
      const x = event.clientX - bounds.left;
      const y = event.clientY - bounds.top;
      if (x < 79 || x > bounds.width - 16 || y < 29 || y > HEIGHT - 35) return;
      const time = page.start_s + (page.end_s - page.start_s) * (x - 79) / (bounds.width - 95);
      const sample = Math.min(page.sample_count - 1, Math.round(time * page.sampling_hz));
      onMark(sample / page.sampling_hz);
    }} />;
}

function ChannelSettings({ projectId, page, selected, onChange }: {
  projectId: string; page: RecordingTimeline; selected: number[]; onChange: (channels: number[]) => void;
}) {
  const { channels, recording, start_s, end_s } = page;
  const [filter, setFilter] = useState('');
  const [badOnly, setBadOnly] = useState(false);
  const [clusterMode, setClusterMode] = useState<'auto' | 'fixed'>('auto');
  const [clusterCount, setClusterCount] = useState('');
  const [clusterResult, setClusterResult] = useState<RecordingChannelClusters>();
  const [clusterFilter, setClusterFilter] = useState('all');
  const [clusterBusy, setClusterBusy] = useState(false);
  const [clusterError, setClusterError] = useState('');
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  const k = clusterMode === 'fixed' ? Number(clusterCount) : undefined;
  const invalidK = k !== undefined && (!Number.isInteger(k) || k < 1 || k > channels.length);
  const computeClusters = async () => {
    if (clusterBusy || invalidK) return;
    const controller = new AbortController();
    request.current = controller;
    setClusterBusy(true);
    setClusterError('');
    try {
      const result = await clusterRecordingChannels(projectId, recording, { start_s, end_s, k }, controller.signal);
      if (!controller.signal.aborted) {
        setClusterResult(result);
        setClusterFilter('all');
      }
    } catch (failure) {
      if (!controller.signal.aborted) setClusterError(formatApiError(failure));
    } finally {
      if (!controller.signal.aborted) setClusterBusy(false);
    }
  };

  const staleClusters = clusterResult && (
    clusterResult.start_s !== start_s || clusterResult.end_s !== end_s || (clusterResult.k ?? undefined) !== k
  );
  const clusterMembers = clusterFilter === 'all' ? null : new Set(
    clusterFilter === 'unclustered' ? clusterResult?.unclustered
      : clusterFilter === 'insufficient' ? clusterResult?.insufficient
        : clusterResult?.clusters[Number(clusterFilter)]?.channels,
  );
  const query = filter.trim().toLowerCase();
  const available = channels.filter(channel => (!badOnly || channel.bad)
    && (!clusterMembers || clusterMembers.has(channel.index)) && channel.name.toLowerCase().includes(query));
  const visible = new Set(available.map(channel => channel.index));
  const selection = new Set(selected);
  const setMatching = (invert: boolean) => onChange(channels.filter(channel =>
    visible.has(channel.index) ? !invert || !selection.has(channel.index) : selection.has(channel.index),
  ).map(channel => channel.index));

  return (
    <details className="raw-channel-settings">
      <summary>Channel settings · {selected.length} selected</summary>
      <div className="raw-channel-filter">
        <label>Filter channels
          <input type="search" value={filter} onChange={event => setFilter(event.target.value)} placeholder="Name or wavelength" />
        </label>
        <label className="raw-channel-option">
          <input type="checkbox" checked={badOnly} onChange={event => setBadOnly(event.target.checked)} />
          Only marked bad
        </label>
        <div className="button-group" role="group" aria-label="Channel selection actions">
          <button type="button" className="ghost-button compact" disabled={!available.length}
            onClick={() => setMatching(false)}>Select all</button>
          <button type="button" className="ghost-button compact" aria-disabled={!selected.length}
            title="Clear all selected channels" onClick={() => { if (selected.length) onChange([]); }}>Clear all</button>
          <button type="button" className="ghost-button compact" disabled={!available.length}
            onClick={() => setMatching(true)}>Invert selection</button>
        </div>
      </div>
      <div className="raw-channel-clustering">
        <label>Clustering method
          <select value={clusterMode} disabled={clusterBusy} onChange={event => {
            setClusterMode(event.target.value === 'fixed' ? 'fixed' : 'auto');
            setClusterError('');
          }}>
            <option value="auto">Auto</option>
            <option value="fixed">Fixed k (K-medoids)</option>
          </select>
        </label>
        {clusterMode === 'fixed' && <label>Total clusters (k)
          <input type="number" min="1" max={channels.length} step="1" placeholder="e.g. 4"
            disabled={clusterBusy} value={clusterCount} onChange={event => {
              setClusterCount(event.target.value);
              setClusterError('');
            }} />
        </label>}
        <button type="button" className="ghost-button compact" aria-disabled={clusterBusy || invalidK} onClick={() => void computeClusters()}>
          {staleClusters ? 'Re-cluster view' : 'Cluster channels'}
        </button>
        {clusterResult && <label>Channel cluster
          <select value={clusterFilter} onChange={event => setClusterFilter(event.target.value)}>
            <option value="all">All channels</option>
            {clusterResult.clusters.map((cluster, index) =>
              <option key={index} value={index}>
                {cluster.signal} · Cluster {index + 1} ({cluster.channels.length})
              </option>)}
            {!!clusterResult.unclustered.length && (
              <option value="unclustered">Unclustered ({clusterResult.unclustered.length})</option>
            )}
            {!!clusterResult.insufficient.length && (
              <option value="insufficient">Flat or insufficient data ({clusterResult.insufficient.length})</option>
            )}
          </select>
        </label>}
        {clusterResult && <button type="button" className="ghost-button compact" aria-disabled={clusterBusy} onClick={() => {
          if (clusterBusy) return;
          setClusterResult(undefined);
          setClusterFilter('all');
          setClusterError('');
        }}>Clear clusters</button>}
      </div>
      <p role="status" className={clusterBusy || !clusterResult ? 'visually-hidden' : 'muted'}>
        {clusterBusy ? 'Clustering channels…' : clusterResult && (
          <>Detrended raw signal · {clusterResult.method === 'auto' && clusterResult.threshold !== null
            ? `r ≥ ${clusterResult.threshold.toFixed(2)}`
            : `K-medoids · k = ${clusterResult.k}`}
            {' · '}{timeLabel.format(clusterResult.start_s)}–{timeLabel.format(clusterResult.end_s)} s · {format.format(clusterResult.sampled_times)} time samples
            {clusterResult.sampled_times < 20 ? ' · At least 20 samples are needed to group channels'
              : (clusterResult.sampled_times < 40 || clusterResult.end_s - clusterResult.start_s < 5) && ' · Short window'}
            {staleClusters && ' · Recompute for the current settings'}
          </>
        )}
      </p>
      {clusterError && <p role="alert">{clusterError}</p>}
      <p className="muted" aria-live="polite">{available.length} matching · {selected.length} selected</p>
      {available.length ? (
        <div className="raw-channel-options" role="group" aria-label="Channels to display">
          {available.map(channel => {
            const checked = selection.has(channel.index);
            return <label key={channel.index} className="raw-channel-option">
              <input type="checkbox" checked={checked} onChange={() => onChange(checked
                ? selected.filter(index => index !== channel.index)
                : [...selected, channel.index].sort((a, b) => a - b))} />
              {channel.name}{channel.bad ? ' · marked bad' : ''}
            </label>;
          })}
        </div>
      ) : <p>No channels match the current filter.</p>}
    </details>
  );
}

function ChannelPlot({ projectId, page, channel, annotations, onChanged, onLocate }: {
  projectId: string; page: RecordingTimeline; channel: RecordingChannel;
  annotations: RecordingAnnotation[]; onChanged: () => void; onLocate: (time: number) => void;
}) {
  const [draft, setDraft] = useState<ReturnType<typeof newAnnotation> | null>(null);
  const values = page.points.map(point => point.value);
  return (
    <section className="raw-channel-plot" aria-label={channel.name}>
      <h4>{channel.name}</h4>
      <p className="muted">{TRACE_KIND[page.signal_kind] ?? page.signal_kind}
        {channel.unit && ` · ${channel.unit}`}{channel.bad && ' · marked bad'}
        {page.smoothing_s > 0 && ` · ${timeLabel.format(page.smoothing_s)} s moving average`}</p>
      {values.length ? <>
        <RawTrace page={page} name={channel.name} unit={channel.unit} annotations={annotations}
          onMark={time => { if (!draft) setDraft(newAnnotation(channel.index, time)); }} />
        <p className="muted">
          Range {formatValue.format(Math.min(...values))} to {formatValue.format(Math.max(...values))}
          {channel.unit && ` ${channel.unit}`}.
        </p>
      </> : <p>No finite samples for this channel in the selected range.</p>}
      <RecordingAnnotations projectId={projectId} recording={page.recording} duration={page.duration_s}
        annotations={annotations} draft={draft} setDraft={setDraft} onChanged={onChanged} onLocate={onLocate}
        onAdd={() => setDraft(newAnnotation(channel.index, page.start_s))} />
    </section>
  );
}

function RecordingInspector({ projectId, recording }: { projectId: string; recording: string }) {
  const [request, setRequest] = useState<{
    channels: number[]; start_s?: number; end_s?: number; smoothing_s: number;
  }>({ channels: [0], smoothing_s: 0 });
  const [pages, setPages] = useState<RecordingTimeline[]>([]);
  const traceCache = useRef({ key: '', traces: new Map<number, RecordingTimeline>() });
  const controlsRef = useRef<HTMLElement>(null);
  const [smoothWindow, setSmoothWindow] = useState('1');
  const [rangeDraft, setRangeDraft] = useState<{ start: string; end: string } | null>(null);
  const [rangeError, setRangeError] = useState(false);
  const [annotationVersion, setAnnotationVersion] = useState(0);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  const loadAnnotations = useMemo(() => (signal: AbortSignal) =>
    listRecordingAnnotations(projectId, recording, signal), [projectId, recording]);
  // Keep the existing annotation list visible between mutations.
  const [annotations, setAnnotations] = useState<RecordingAnnotation[]>([]);
  const [annotationError, setAnnotationError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    loadAnnotations(controller.signal).then(result => {
      if (!controller.signal.aborted) {
        setAnnotations(result);
        setAnnotationError('');
      }
    }).catch(failure => {
      if (!controller.signal.aborted) setAnnotationError(formatApiError(failure));
    });
    return () => controller.abort();
  }, [loadAnnotations, annotationVersion]);
  const refreshAnnotations = () => setAnnotationVersion(version => version + 1);

  const annotationsByChannel = useMemo(() => {
    const grouped = new Map<number, RecordingAnnotation[]>();
    for (const annotation of annotations) {
      const channel = grouped.get(annotation.channel);
      if (channel) channel.push(annotation);
      else grouped.set(annotation.channel, [annotation]);
    }
    return grouped;
  }, [annotations]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setError('');
    const { channels, ...window } = request;
    const key = JSON.stringify([projectId, recording, window.start_s ?? 0, window.end_s, window.smoothing_s]);
    if (traceCache.current.key !== key) traceCache.current = { key, traces: new Map() };
    const { traces } = traceCache.current;
    const missing = channels.filter(channel => !traces.has(channel));
    const showLoaded = () => setPages(channels.flatMap(channel => traces.get(channel) ?? []));
    setLoading(missing.length > 0);
    if (!missing.length) {
      if (channels.length) showLoaded();
      return;
    }

    // Keep requests bounded when many channels are selected, with no limit on the charts shown.
    const remaining = missing.values();
    const readChannel = async () => {
      for (const channel of remaining) {
        if (signal.aborted) return;
        const trace = await getRecordingTimeline(projectId, recording, { ...window, channel }, signal);
        if (signal.aborted) return;
        if (trace.recording !== recording || trace.channel !== channel) {
          throw new Error('The server returned a different recording or channel.');
        }
        traces.set(channel, trace);
      }
    };
    Promise.all(Array.from({ length: Math.min(missing.length, MAX_CONCURRENT_TRACE_READS) }, readChannel)).then(() => {
      if (signal.aborted) return;
      showLoaded();
      setLoading(false);
    }).catch(failure => {
      if (signal.aborted) return;
      controller.abort();
      setError(formatApiError(failure));
      setLoading(false);
    });
    return () => controller.abort();
  }, [projectId, recording, request]);

  const page = pages[0];
  const hasRecording = Boolean(page);
  useEffect(() => {
    const controls = controlsRef.current;
    const scroller = controls?.closest<HTMLElement>('.data-import');
    if (!controls || !scroller) return;
    const measure = () => scroller.style.setProperty('--recording-controls-height', `${controls.offsetHeight}px`);
    const observer = new ResizeObserver(measure);
    observer.observe(controls);
    measure();
    return () => {
      observer.disconnect();
      scroller.style.removeProperty('--recording-controls-height');
    };
  }, [hasRecording]);
  const windowUnavailable = loading || !request.channels.length;
  const setTimeWindow = (start?: number, end?: number) => {
    setRangeDraft(null);
    setRangeError(false);
    setRequest(current => ({ ...current, start_s: start, end_s: end }));
  };
  const changeWindow = (scale: number, pan = 0, centerOverride?: number) => {
    if (!page || windowUnavailable) return;
    const span = page.end_s - page.start_s;
    const width = Math.min(page.duration_s, Math.max(2 / page.sampling_hz, scale * span));
    const center = centerOverride ?? (page.start_s + page.end_s) / 2 + pan * span;
    const start = Math.max(0, Math.min(page.duration_s - width, center - width / 2));
    setTimeWindow(start, Math.min(page.duration_s, start + width));
  };

  const visiblePlots = pages.filter(trace => request.channels.includes(trace.channel));
  const span = page ? page.end_s - page.start_s : 0;
  const smoothSeconds = Number(smoothWindow);
  const smoothWindowValid = smoothSeconds >= 0.1 && smoothSeconds <= 60;
  const rangeStart = rangeDraft?.start ?? inputTimeLabel.format(request.start_s ?? 0);
  const currentEnd = request.end_s ?? page?.duration_s;
  const rangeEnd = rangeDraft?.end ?? (currentEnd === undefined ? '' : (
    currentEnd === page?.duration_s ? String(currentEnd) : inputTimeLabel.format(currentEnd)
  ));

  return <>
    {error && <p role="alert">{error} <button type="button" className="ghost-button compact" onClick={() => setRequest({ ...request })}>Retry</button></p>}
    {page && (
      <>
        <ChannelSettings projectId={projectId} page={page} selected={request.channels}
          onChange={channels => setRequest({ ...request, channels })} />
        <a className="raw-controls-jump" href="#raw-recording-controls">Go to recording controls</a>
        <p>{page.channels.length} channels · {format.format(page.sample_count)} samples · {format.format(page.sampling_hz)} Hz · {format.format(page.duration_s)} s</p>
        {request.smoothing_s > 0 && !smoothWindowValid && <p>Enter a smoothing window from 0.1 to 60 seconds.</p>}
        {!request.channels.length && <p>Select channels to display a signal trace.</p>}
        {annotationError && <p role="alert">{annotationError} <button type="button" className="ghost-button compact"
          onClick={refreshAnnotations}>Retry annotations</button></p>}
        {visiblePlots.length > 0 && <>
          <p className="muted" aria-live="polite">{timeLabel.format(page.start_s)}–{timeLabel.format(page.end_s)} s</p>
          {page.downsampled && <p className="muted">Overview preserves local extrema. Zoom in to inspect individual samples.</p>}
          {visiblePlots.map(trace => <ChannelPlot key={trace.channel} projectId={projectId} page={trace}
            channel={trace.channels[trace.channel]} annotations={annotationsByChannel.get(trace.channel) ?? NO_ANNOTATIONS}
            onChanged={refreshAnnotations} onLocate={time => changeWindow(Math.min(1, 20 / span), 0, time)} />)}
        </>}
        <footer ref={controlsRef} id="raw-recording-controls" className="raw-recording-controls"
          role="region" aria-label="Recording controls" tabIndex={-1}>
          <div className="raw-recording-control-strip">
            <div className="raw-recording-control-group raw-smoothing" role="group" aria-label="Smoothing">
              <label className="raw-channel-option">
                <input type="checkbox" checked={request.smoothing_s > 0}
                  onChange={event => setRequest({ ...request, smoothing_s: event.target.checked ? (smoothWindowValid ? smoothSeconds : 1) : 0 })} />
                Smooth
              </label>
              {request.smoothing_s > 0 && <label>
                <input aria-label="Smooth window (s)" type="number" min="0.1" max="60" step="any"
                  value={smoothWindow} onChange={event => {
                    const next = event.target.value;
                    setSmoothWindow(next);
                    const seconds = Number(next);
                    if (seconds >= 0.1 && seconds <= 60) setRequest({ ...request, smoothing_s: seconds });
                  }} />
                <span aria-hidden="true">s</span>
              </label>}
            </div>
            <div className="raw-recording-control-group" role="group" aria-label="Zoom">
              <button type="button" className="ghost-button compact raw-zoom-direction" aria-label="Zoom in" title="Zoom in"
                aria-disabled={windowUnavailable || span <= 2 / page.sampling_hz}
                onClick={() => { if (span > 2 / page.sampling_hz) changeWindow(0.5); }}>
                <span>Zoom in</span><ZoomIn size={16} aria-hidden="true" />
              </button>
              <button type="button" className="ghost-button compact raw-zoom-direction" aria-label="Zoom out" title="Zoom out"
                aria-disabled={windowUnavailable || span >= page.duration_s}
                onClick={() => { if (span < page.duration_s) changeWindow(2); }}>
                <span>Zoom out</span><ZoomOut size={16} aria-hidden="true" />
              </button>
              <button type="button" className="ghost-button compact" onClick={() => setTimeWindow()}>Full recording</button>
            </div>
            <div className="raw-recording-control-group raw-time-pan" role="group" aria-label="Pan time window">
              <button type="button" className="ghost-button compact" aria-label="Earlier" title="Earlier"
                aria-disabled={windowUnavailable || page.start_s === 0}
                onClick={() => { if (page.start_s > 0) changeWindow(1, -0.8); }}>
                <ArrowLeft size={16} aria-hidden="true" />
              </button>
              <button type="button" className="ghost-button compact" aria-label="Later" title="Later"
                aria-disabled={windowUnavailable || page.end_s >= page.duration_s}
                onClick={() => { if (page.end_s < page.duration_s) changeWindow(1, 0.8); }}>
                <ArrowRight size={16} aria-hidden="true" />
              </button>
            </div>
            <form className="raw-recording-control-group raw-time-range" aria-label="Set time range" noValidate onSubmit={event => {
              event.preventDefault();
              if (windowUnavailable) return;
              const start = Number(rangeStart);
              const end = Number(rangeEnd);
              if (!rangeStart.trim() || !rangeEnd.trim() || !(start >= 0 && start < end && end <= page.duration_s)) {
                setRangeError(true);
                return;
              }
              setTimeWindow(start, end);
            }}>
              <label>Start
                <input aria-label="Start (s)" type="number" min="0" max={page.duration_s} step="any" value={rangeStart}
                  aria-invalid={rangeError} aria-describedby={rangeError ? 'raw-time-range-error' : undefined}
                  onChange={event => {
                    setRangeDraft({ start: event.target.value, end: rangeEnd });
                    setRangeError(false);
                  }} />
              </label>
              <label>End
                <input aria-label="End (s)" type="number" min="0" max={page.duration_s} step="any" value={rangeEnd}
                  aria-invalid={rangeError} aria-describedby={rangeError ? 'raw-time-range-error' : undefined}
                  onChange={event => {
                    setRangeDraft({ start: rangeStart, end: event.target.value });
                    setRangeError(false);
                  }} />
                <span aria-hidden="true">s</span>
              </label>
              <button type="submit" className="ghost-button compact" aria-disabled={windowUnavailable}>Set range</button>
            </form>
          </div>
          {rangeError && <p role="alert" id="raw-time-range-error">Enter an increasing time range within the recording.</p>}
        </footer>
      </>
    )}
  </>;
}

export function RawRecordingPanel({ projectId }: { projectId: string }) {
  const [choice, setChoice] = useState('');
  const load = useMemo(() => (signal: AbortSignal) => listRawRecordings(projectId, signal), [projectId]);
  const { data, error, loading } = useAsyncResource(load);
  const active = data?.includes(choice) ? choice : data?.[0];
  return (
    <section className="workflow-panel raw-recording-panel" aria-labelledby="raw-recordings-title">
      <h3 id="raw-recordings-title" tabIndex={-1}>Raw Recordings</h3>
      {loading && <p role="status">Loading discovered recordings…</p>}
      {error && <p role="alert">{error}</p>}
      {!loading && !error && !active && <p>Discover a dataset containing SNIRF recordings to inspect its signals.</p>}
      {active && data && <>
        <label>Recording
          <select value={active} onChange={event => setChoice(event.target.value)}>
            {data.map(path => <option key={path} value={path}>{path}</option>)}
          </select>
        </label>
        <RecordingInspector key={active} projectId={projectId} recording={active} />
      </>}
    </section>
  );
}
