'use client';
import { cx } from '@/lib/styles';

import { useEffect, useState } from 'react';
import { Crosshair, Eye, Pause, Play, Smartphone, Video, VideoOff, Wind, ZapOff } from 'lucide-react';
import { api } from '@/lib/api';
import { useData } from '@/lib/use-data';
import { PageHeading } from './admin-pages';
import { Badge, Empty, Loading, Notice } from './ui';

type TaskStatus = { label: string | null; probs: number[] | null; classes: string[]; state: string; confirmed: boolean; confidence: number | null };
type LiveStatus = {
  view: string;
  faces: number;
  identity: { driver_id: number | null; name: string | null; code: string | null; score: number; matched: boolean } | null;
  alerts: Record<string, 'WARNING' | 'CRITICAL'>;
  tasks: Record<string, TaskStatus>;
  eyes: { ear: number; mar: number; ear_thr: number; mar_thr: number } | null;
  pose: { yaw: number; pitch: number; deviation: number } | null;
  phone: { conf: number } | null;
  calibrating: boolean;
  driver_present?: boolean;
  paused?: boolean;
  analyze_fps: number;
  analyze_ms: number;
};
type LiveDevice = { device_id: string; online: boolean; streaming: boolean; viewers: number; status: LiveStatus | null; updated_at: string | null };

const TILES = [
  { flag: 'drowsiness', task: 'vigilance', cls: 'drowsy', name: 'Ngủ gật', icon: Eye },
  { flag: 'yawn', task: 'yawn', cls: 'yawn', name: 'Ngáp', icon: Wind },
  { flag: 'distraction', task: 'behavior', cls: 'distracted', name: 'Mất tập trung', icon: ZapOff },
  { flag: 'phone', task: 'behavior', cls: 'phone', name: 'Dùng điện thoại', icon: Smartphone },
] as const;
const card = 'p-[1.1rem] rounded-[var(--radius-lg)] border-[2px] border-solid [border-color:var(--border-strong)] bg-none bg-[var(--bg-surface)] [box-shadow:var(--shadow-hard)]';
const button = 'px-[1rem] py-[0.55rem] rounded-[10px] border-[2px] border-solid [border-color:var(--border-strong)] gap-[0.5rem] bg-none [font-family:inherit] text-[0.84rem] font-medium text-[var(--ink)] cursor-pointer inline-flex items-center justify-center whitespace-nowrap bg-[var(--bg-surface)] [box-shadow:var(--shadow-hard-sm)] [&:disabled]:cursor-not-allowed [&:disabled]:opacity-[0.55] [&:not(:disabled):hover]:bg-[var(--bg-subtle)]';

export default function LiveMonitor() {
  const { data, loading, error, refresh } = useData<LiveDevice[]>('live/devices', []);
  const [selected, setSelected] = useState('');
  const [notice, setNotice] = useState({ error: '', success: '' });
  const [switching, setSwitching] = useState(false);
  useEffect(() => {
    const timer = setInterval(() => void refresh(), 1000);
    return () => clearInterval(timer);
  }, [refresh]);
  const device = data.find((d) => d.device_id === selected) || data.find((d) => d.online) || data[0];
  async function calibrate() {
    if (!device) return;
    setNotice({ error: '', success: '' });
    try {
      await api(`live/${device.device_id}/calibrate`, { method: 'POST', body: '{}' });
      setNotice({ error: '', success: 'Đã gửi lệnh hiệu chỉnh. Tài xế nhìn thẳng, mắt mở bình thường trong 2 giây.' });
    } catch (err) {
      setNotice({ error: err instanceof Error ? err.message : 'Không gửi được lệnh.', success: '' });
    }
  }
  const paused = !!device?.status?.paused;
  async function toggleMonitoring() {
    if (!device) return;
    const enable = paused;
    if (!enable && !window.confirm(`Tạm dừng giám sát trên ${device.device_id}? Sẽ không có cảnh báo, giọng nói hay điểm danh tự động cho tới khi bật lại.`)) return;
    setSwitching(true);
    setNotice({ error: '', success: '' });
    try {
      await api(`live/${device.device_id}/monitoring`, { method: 'POST', body: JSON.stringify({ enabled: enable }) });
      setNotice({ error: '', success: enable ? 'Đã bật lại giám sát.' : 'Đã tạm dừng giám sát. Camera vẫn hiển thị nhưng không phân tích.' });
      await refresh();
    } catch (err) {
      setNotice({ error: err instanceof Error ? err.message : 'Không gửi được lệnh.', success: '' });
    } finally {
      setSwitching(false);
    }
  }
  return (
    <>
      <PageHeading eyebrow="TRỰC TIẾP" title="Giám sát trực tiếp"
        description="Video và trạng thái tài xế từ agent trên Raspberry Pi, cập nhật mỗi giây.">
        {data.length > 1 && (
          <select className={button} value={device?.device_id || ''} onChange={(e) => setSelected(e.target.value)} aria-label="Chọn thiết bị">
            {data.map((d) => <option key={d.device_id} value={d.device_id}>{d.device_id}{d.online ? '' : ' (offline)'}</option>)}
          </select>
        )}
        <button
          className={cx(button, paused ? 'bg-[var(--mint)]! text-[#11141c]!' : 'text-[#b42318]!')}
          onClick={() => void toggleMonitoring()}
          disabled={!device?.online || switching}
          aria-pressed={!paused}
          title={paused ? 'Bật lại phân tích, cảnh báo và điểm danh tự động' : 'Tạm dừng phân tích, cảnh báo và điểm danh tự động'}
        >
          {paused ? <><Play size={15} /> Bật giám sát</> : <><Pause size={15} /> Tạm dừng giám sát</>}
        </button>
        <button className={button} onClick={() => void calibrate()} disabled={!device?.online || paused}>
          <Crosshair size={15} /> Hiệu chỉnh
        </button>
      </PageHeading>
      <Notice error={error || notice.error} success={notice.success} />
      {!device ? (loading ? <Loading /> : (
        <div className={card}>
          <Empty title="Chưa có agent nào kết nối">Chạy agent.py trên Raspberry Pi với cùng DEVICE_API_KEY của backend.</Empty>
        </div>
      )) : (
        <div className="gap-[1.1rem] grid grid-cols-[minmax(0,_1.6fr)_minmax(300px,_1fr)] [@media(width<=1100px)]:grid-cols-[1fr]">
          <Stream device={device} />
          <StatusPanel device={device} />
        </div>
      )}
    </>
  );
}

function Stream({ device }: { device: LiveDevice }) {
  // Remount the <img> when the device comes back online so the MJPEG connection is reopened.
  const [attempt, setAttempt] = useState(0);
  const [broken, setBroken] = useState(false);
  useEffect(() => { setBroken(false); setAttempt((a) => a + 1); }, [device.device_id, device.online]);
  useEffect(() => {
    if (!broken) return;
    const timer = setTimeout(() => { setBroken(false); setAttempt((a) => a + 1); }, 3000);
    return () => clearTimeout(timer);
  }, [broken]);
  return (
    <div className={cx(card, 'p-[0.6rem]')}>
      <div className="relative rounded-[12px] overflow-hidden bg-[#0b0f19] aspect-[4/3] flex items-center justify-center">
        {device.online && !broken ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img key={`${device.device_id}-${attempt}`} src={`/api/v1/live/${encodeURIComponent(device.device_id)}/stream?a=${attempt}`}
            alt={`Camera ${device.device_id}`} className="w-[100%] h-[100%] object-contain" onError={() => setBroken(true)} />
        ) : (
          <div className="gap-[0.5rem] flex flex-col items-center text-[#94a3b8] text-[0.85rem]">
            <VideoOff size={32} strokeWidth={1.5} />
            {device.online ? 'Mất kết nối video. Đang thử lại…' : 'Thiết bị offline'}
          </div>
        )}
        <div className="absolute top-[0.6rem] left-[0.6rem] gap-[0.4rem] flex">
          <Badge tone={device.online ? 'green' : 'neutral'}>{device.online ? 'LIVE' : 'OFFLINE'}</Badge>
          {device.online && device.status?.paused && <Badge tone="yellow">TẠM DỪNG GIÁM SÁT</Badge>}
          <Badge>{device.device_id}</Badge>
        </div>
      </div>
      <div className="px-[0.4rem] pt-[0.6rem] gap-[1rem] flex flex-wrap text-[0.78rem] text-[var(--ink-muted)]">
        <span><Video size={13} className="inline mr-[0.3rem]" />Camera {device.status?.view === 'side' ? 'bên phải' : 'trước mặt'}</span>
        {device.status && <span>Phân tích {device.status.analyze_fps} khung/giây · {device.status.analyze_ms} ms/khung</span>}
        {device.updated_at && <span>Cập nhật {new Date(device.updated_at).toLocaleTimeString('vi-VN')}</span>}
      </div>
    </div>
  );
}

function StatusPanel({ device }: { device: LiveDevice }) {
  const s = device.status;
  if (!s) return <div className={card}><Empty title="Chưa có dữ liệu">Agent chưa gửi trạng thái.</Empty></div>;
  if (s.paused) return (
    <div className={card}>
      <Empty title="Giám sát đang tạm dừng">
        Agent không phân tích khung hình: không cảnh báo, không giọng nói, không điểm danh tự động.
        Bấm “Bật giám sát” để tiếp tục.
      </Empty>
    </div>
  );
  const id = s.identity;
  return (
    <div className="gap-[1.1rem] flex flex-col">
      <div className={card}>
        <span className="text-[0.7rem] font-medium tracking-[0.1em] text-[var(--ink-muted)]">NGƯỜI LÁI</span>
        <div className="mt-[0.35rem] gap-[0.6rem] flex items-center justify-between flex-wrap">
          <strong className="font-medium text-[1.15rem]">
            {!s.faces ? (s.driver_present === false ? 'Ghế trống' : 'Không thấy khuôn mặt') : id?.matched ? id.name : 'Người lạ'}
          </strong>
          {s.faces > 0 && id && (
            <Badge tone={id.matched ? 'green' : 'yellow'}>{id.matched ? `${id.code || 'Tài xế'} · ${Math.round(id.score * 100)}%` : `khớp ${Math.round(id.score * 100)}%`}</Badge>
          )}
        </div>
        {s.calibrating && <p className="m-[0] mt-[0.4rem] text-[0.78rem] text-[var(--ink-muted)]">Đang hiệu chỉnh cho người lái này…</p>}
      </div>
      <div className="gap-[0.75rem] grid grid-cols-[1fr_1fr]">
        {TILES.map((t) => <Tile key={t.flag} tile={t} status={s} />)}
      </div>
      <div className={cx(card, 'gap-[0.4rem] grid grid-cols-[1fr_1fr] text-[0.82rem]')}>
        <Stat label="EAR (mắt)" value={s.eyes ? `${s.eyes.ear.toFixed(3)} / ngưỡng ${s.eyes.ear_thr.toFixed(2)}` : '—'} />
        <Stat label="MAR (miệng)" value={s.eyes ? `${s.eyes.mar.toFixed(2)} / ngưỡng ${s.eyes.mar_thr}` : '—'} />
        <Stat label="Hướng đầu" value={s.pose ? `yaw ${s.pose.yaw.toFixed(2)} · pitch ${s.pose.pitch.toFixed(2)}` : '—'} />
        <Stat label="Điện thoại" value={s.phone ? `${Math.round(s.phone.conf * 100)}%` : 'không thấy'} />
      </div>
    </div>
  );
}

function Tile({ tile, status }: { tile: (typeof TILES)[number]; status: LiveStatus }) {
  const task = status.tasks[tile.task];
  const level = status.alerts[tile.flag];
  const prob = task?.probs ? task.probs[task.classes.indexOf(tile.cls)] : null;
  const detecting = !level && task?.state === tile.cls;
  const Icon = tile.icon;
  return (
    <div className={cx('p-[0.85rem] rounded-[14px] border-[2px] border-solid bg-none',
      level === 'CRITICAL' && '[border-color:#dc2626] bg-[#fee2e2] text-[#7f1d1d]',
      level === 'WARNING' && '[border-color:#d97706] bg-[#fef3c7] text-[#78350f]',
      !level && '[border-color:var(--border)] bg-[var(--bg-surface)]')}>
      <div className="gap-[0.4rem] flex items-center text-[0.8rem] font-medium"><Icon size={15} />{tile.name}</div>
      <div className="mt-[0.3rem] text-[1.5rem] font-medium leading-[1.1]">{prob == null ? '—' : `${Math.round(prob * 100)}%`}</div>
      <div className="mt-[0.4rem] h-[5px] rounded-[3px] bg-[var(--bg-subtle)] overflow-hidden">
        <i className={cx('block h-[100%]', level ? 'bg-current' : 'bg-[var(--primary)]')} style={{ width: `${(prob || 0) * 100}%` }} />
      </div>
      <div className="mt-[0.35rem] text-[0.74rem] font-medium">
        {level ? 'CẢNH BÁO' : detecting ? 'Đang phát hiện…' : prob == null ? 'Không có dữ liệu' : 'Bình thường'}
      </div>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <span className="block text-[0.7rem] text-[var(--ink-muted)]">{label}</span>
      <span className="font-medium">{value}</span>
    </div>
  );
}
