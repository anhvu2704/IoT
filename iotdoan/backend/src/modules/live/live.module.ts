import { BadRequestException, Body, Controller, Get, Headers, Module, NotFoundException, Param, Post, Req, Res } from '@nestjs/common';
import { ApiOperation, ApiTags } from '@nestjs/swagger';
import { IsBoolean, IsObject, IsOptional, IsString, Matches, MaxLength } from 'class-validator';
import { and, eq, isNotNull } from 'drizzle-orm';
import { FastifyReply, FastifyRequest } from 'fastify';
import { DrizzleService } from '../../drizzle/drizzle.service';
import { drivers } from '../../drizzle/schemas/drivers.schema';
import { DeviceOnly, Roles } from '../auth/auth.guard';
import { LiveService } from './live.service';

const DEVICE_ID = /^[A-Za-z0-9_-]{1,100}$/;
function deviceId(value: string) {
  if (!DEVICE_ID.test(value || '')) throw new BadRequestException('Cần mã thiết bị hợp lệ.');
  return value;
}

class MonitoringDto {
  @IsBoolean() enabled: boolean;
}

class LivePushDto {
  @IsOptional() @IsString() @MaxLength(1_400_000) @Matches(/^[A-Za-z0-9+/=]+$/)
  frame?: string; // JPEG base64, không có tiền tố data URL
  @IsOptional() @IsObject()
  status?: Record<string, unknown>;
}

@ApiTags('Live - Video và trạng thái trực tiếp từ agent Raspberry Pi')
@Controller('device')
@DeviceOnly()
export class DeviceLiveController {
  constructor(private live: LiveService, private db: DrizzleService) {}

  @Post('live')
  @ApiOperation({ summary: 'Agent gửi trạng thái DMS và (khi có người xem) khung hình JPEG mới nhất' })
  push(@Headers('x-device-id') id: string, @Body() dto: LivePushDto) {
    const device = deviceId(id);
    let frame: Buffer | null = null;
    if (dto.frame) {
      frame = Buffer.from(dto.frame, 'base64');
      if (!frame.subarray(0, 3).equals(Buffer.from([0xff, 0xd8, 0xff]))) throw new BadRequestException('Khung hình cần là JPEG.');
    }
    this.live.push(device, frame, dto.status || null);
    return { watched: this.live.watched(device), commands: this.live.takeCommands(device) };
  }

  @Get('drivers')
  @ApiOperation({ summary: 'Agent lấy vector khuôn mặt của các tài xế đang hoạt động để nhận diện người lái' })
  async faces() {
    const rows = await this.db.db.select({ id: drivers.id, full_name: drivers.full_name, driver_code: drivers.driver_code,
      face_embedding: drivers.face_embedding }).from(drivers).where(and(eq(drivers.is_active, true), isNotNull(drivers.face_embedding)));
    return rows.map(({ face_embedding, ...row }) => ({ ...row, embedding: JSON.parse(face_embedding as string) as number[] }));
  }
}

@ApiTags('Live - Video và trạng thái trực tiếp từ agent Raspberry Pi')
@Controller('live')
@Roles('admin')
export class LiveController {
  constructor(private live: LiveService) {}

  @Get('devices')
  @ApiOperation({ summary: 'Danh sách agent, trạng thái DMS mới nhất và tình trạng online' })
  devices() { return this.live.list(); }

  @Post(':deviceId/calibrate')
  @ApiOperation({ summary: 'Yêu cầu agent hiệu chỉnh lại tư thế đầu và ngưỡng nhắm mắt cho người đang lái' })
  calibrate(@Param('deviceId') id: string) {
    if (!this.live.command(deviceId(id), 'calibrate')) throw new NotFoundException('Thiết bị đang offline.');
    return { queued: true };
  }

  @Post(':deviceId/monitoring')
  @ApiOperation({ summary: 'Bật / tạm dừng giám sát trên agent (body: { enabled: boolean })' })
  monitoring(@Param('deviceId') id: string, @Body() body: MonitoringDto) {
    if (!this.live.command(deviceId(id), body.enabled ? 'resume' : 'pause')) throw new NotFoundException('Thiết bị đang offline.');
    return { queued: true, enabled: body.enabled };
  }

  @Get(':deviceId/frame')
  @Roles('admin', 'driver') // tài xế xem camera Pi khi check-in / check-out
  @ApiOperation({ summary: 'Khung hình JPEG mới nhất của agent' })
  frame(@Param('deviceId') id: string, @Res() reply: FastifyReply) {
    const frame = this.live.frame(deviceId(id));
    if (!frame) throw new NotFoundException('Thiết bị chưa gửi hình.');
    return reply.header('Cache-Control', 'no-store').type('image/jpeg').send(frame);
  }

  @Get(':deviceId/stream')
  @Roles('admin', 'driver')
  @ApiOperation({ summary: 'Video MJPEG trực tiếp (multipart/x-mixed-replace)' })
  stream(@Param('deviceId') id: string, @Req() request: FastifyRequest, @Res() reply: FastifyReply) {
    const device = deviceId(id);
    reply.hijack();
    const raw = reply.raw;
    raw.writeHead(200, {
      'Content-Type': 'multipart/x-mixed-replace; boundary=frame',
      'Cache-Control': 'no-cache, no-store, no-transform',
      Connection: 'keep-alive',
      'X-Accel-Buffering': 'no',
    });
    let busy = false;
    const write = (frame: Buffer) => {
      if (busy) return; // client chậm: bỏ khung thay vì dồn bộ nhớ
      busy = !raw.write(`--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ${frame.length}\r\n\r\n`);
      busy = !raw.write(frame) || busy;
      raw.write('\r\n');
      if (busy) raw.once('drain', () => { busy = false; });
    };
    const last = this.live.frame(device);
    if (last) write(last);
    const unsubscribe = this.live.subscribe(device, write);
    request.raw.on('close', () => unsubscribe());
  }
}

@Module({ controllers: [DeviceLiveController, LiveController], providers: [LiveService] })
export class LiveModule {}
