import { Injectable } from '@nestjs/common';

type Listener = (frame: Buffer) => void;
interface DeviceState {
  frame?: Buffer;
  frame_at?: number;
  status?: Record<string, unknown>;
  status_at?: number;
  listeners: Set<Listener>;
  commands: string[];
}

/**
 * Latest camera frame and DMS status per Raspberry Pi agent, kept in memory only.
 * Frames are never written to disk or MySQL; confirmed alerts still go through /telemetry.
 */
@Injectable()
export class LiveService {
  static readonly ONLINE_MS = 10000;
  private devices = new Map<string, DeviceState>();

  private state(deviceId: string) {
    let state = this.devices.get(deviceId);
    if (!state) this.devices.set(deviceId, (state = { listeners: new Set(), commands: [] }));
    return state;
  }

  push(deviceId: string, frame: Buffer | null, status: Record<string, unknown> | null) {
    const state = this.state(deviceId);
    const now = Date.now();
    if (status) Object.assign(state, { status, status_at: now });
    if (frame) {
      Object.assign(state, { frame, frame_at: now });
      for (const listener of state.listeners) listener(frame);
    }
  }

  list() {
    const now = Date.now();
    return [...this.devices.entries()].map(([device_id, s]) => ({
      device_id,
      online: !!s.status_at && now - s.status_at < LiveService.ONLINE_MS,
      streaming: !!s.frame_at && now - s.frame_at < LiveService.ONLINE_MS,
      viewers: s.listeners.size,
      status: s.status || null,
      updated_at: s.status_at ? new Date(s.status_at).toISOString() : null,
    }));
  }

  /** Queued for the agent; delivered in the response to its next status push. */
  command(deviceId: string, command: 'calibrate' | 'pause' | 'resume') {
    const state = this.devices.get(deviceId);
    if (!state?.status_at || Date.now() - state.status_at >= LiveService.ONLINE_MS) return false;
    // pause/resume cancel each other: only the latest request reaches the agent.
    if (command !== 'calibrate') state.commands = state.commands.filter(c => c !== 'pause' && c !== 'resume');
    if (!state.commands.includes(command)) state.commands.push(command);
    // Show the new state right away; the agent confirms it in its next status push (~1 s).
    if (command !== 'calibrate' && state.status) state.status = { ...state.status, paused: command === 'pause' };
    return true;
  }

  takeCommands(deviceId: string) {
    const state = this.state(deviceId);
    const commands = state.commands;
    state.commands = [];
    return commands;
  }

  /** Agents ask this to send frames only while someone watches the dashboard. */
  watched(deviceId: string) {
    return (this.devices.get(deviceId)?.listeners.size || 0) > 0;
  }

  frame(deviceId: string) {
    const s = this.devices.get(deviceId);
    return s?.frame && s.frame_at && Date.now() - s.frame_at < LiveService.ONLINE_MS ? s.frame : null;
  }

  subscribe(deviceId: string, listener: Listener) {
    const state = this.state(deviceId);
    state.listeners.add(listener);
    return () => state.listeners.delete(listener);
  }
}
