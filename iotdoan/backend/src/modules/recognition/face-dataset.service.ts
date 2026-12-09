import { BadRequestException, Injectable } from '@nestjs/common';
import { eq } from 'drizzle-orm';
import { DrizzleService } from '../../drizzle/drizzle.service';
import { faceDatasets } from '../../drizzle/schemas/face-datasets.schema';
import { drivers } from '../../drizzle/schemas/drivers.schema';
import { FaceModelService } from './face-model.service';
import { EnrollmentDto } from './enrollment.dto';

type Sample = { embedding: number[]; avatar: string };

@Injectable()
export class FaceDatasetService {
  /** Tổng số ảnh mẫu tối đa khi thêm dồn nhiều lần (mỗi lần gửi tối đa 8). */
  static readonly MAX_SAMPLES = 64;

  constructor(private model: FaceModelService, private db: DrizzleService) {}

  /** Bộ mẫu đã lưu của tài xế (rỗng nếu chưa đăng ký). */
  async existing(driverId: number): Promise<{ samples: Sample[]; media: Buffer | null; mime: string | null; source: string } | null> {
    const [row] = await this.db.db.select().from(faceDatasets).where(eq(faceDatasets.driver_id, driverId));
    if (!row) return null;
    try {
      const samples = JSON.parse(row.samples) as Sample[];
      return Array.isArray(samples) ? { samples, media: row.media_data ?? null, mime: row.media_mime ?? null, source: row.source } : null;
    } catch { return null; }
  }

  async prepare(dto: EnrollmentDto, driverId?: number) {
    if (!dto.images?.length) throw new BadRequestException('Vui lòng thêm ảnh chân dung hoặc quay video khuôn mặt.');
    let media: Buffer | null = null;
    let mime: string | null = null;
    if (dto.capture_source === 'video' && !dto.enrollment_media) throw new BadRequestException('Chưa nhận được video đăng ký. Hãy quay hoặc tải video lại.');
    if (dto.enrollment_media) {
      const match = /^data:(video\/(?:webm|mp4));base64,([A-Za-z0-9+/=]+)$/.exec(dto.enrollment_media);
      if (!match || dto.capture_source !== 'video' || !dto.images?.length) throw new BadRequestException('Video đăng ký không hợp lệ.');
      mime = match[1]; media = Buffer.from(match[2], 'base64');
      if (media.length > 8_000_000 || media.length < 12) throw new BadRequestException('Video cần nhỏ hơn 8 MB.');
      if (mime === 'video/webm' ? media.subarray(0, 4).toString('hex') !== '1a45dfa3' : media.subarray(4, 8).toString() !== 'ftyp') {
        throw new BadRequestException('Định dạng video không hợp lệ. Chọn WebM hoặc MP4.');
      }
    }
    const old = dto.append && driverId ? await this.existing(driverId) : null;
    if (old && old.samples.length + dto.images.length > FaceDatasetService.MAX_SAMPLES) {
      throw new BadRequestException(`Bộ mẫu đã có ${old.samples.length} ảnh, tối đa ${FaceDatasetService.MAX_SAMPLES}. Hãy chọn thay toàn bộ để đăng ký lại.`);
    }
    const result = await this.model.encodeSamples(dto.images, old?.samples.map(sample => sample.embedding) || []);
    const source = dto.capture_source || 'photos';
    if (!old) return { ...result, media, mime, source };
    // Giữ ảnh đại diện cũ; video lưu bản mới nhất (nếu lần này không có video thì giữ video cũ).
    return { ...result, avatar_url: old.samples[0]?.avatar || result.avatar_url, samples: [...old.samples, ...result.samples],
      media: media ?? old.media, mime: media ? mime : old.mime, source: old.source === source ? source : 'mixed' };
  }

  async persist(tx: DrizzleService['db'], driverId: number, prepared: Awaited<ReturnType<FaceDatasetService['prepare']>>) {
    await tx.update(drivers).set({ face_embedding: prepared.face_embedding, avatar_url: prepared.avatar_url }).where(eq(drivers.id, driverId));
    const data = { samples: JSON.stringify(prepared.samples), sample_count: prepared.samples.length,
      source: prepared.source, media_data: prepared.media, media_mime: prepared.mime, enrolled_at: new Date() };
    await tx.insert(faceDatasets).values({ driver_id: driverId, ...data }).onDuplicateKeyUpdate({ set: data });
  }

  async summary(driverId: number) {
    const [data] = await this.db.db.select({ sample_count: faceDatasets.sample_count, source: faceDatasets.source,
      enrolled_at: faceDatasets.enrolled_at }).from(faceDatasets).where(eq(faceDatasets.driver_id, driverId));
    return data || { sample_count: 0, source: null, enrolled_at: null };
  }
}
