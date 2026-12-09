import { Injectable } from '@nestjs/common';
import { DrizzleService } from '../../drizzle/drizzle.service';
import { attendances } from '../../drizzle/schemas/attendances.schema';
import { drivers } from '../../drizzle/schemas/drivers.schema';
import { and, eq, desc, gte, lt } from 'drizzle-orm';
import { AutoAttendanceDto } from './dto/auto-attendance.dto';
import { RecordAttendanceDto } from './dto/record-attendance.dto';

@Injectable()
export class AttendanceRepository {
  constructor(private readonly drizzle: DrizzleService) {}

  async findAll() {
    return this.drizzle
      .select({
        id: attendances.id,
        driver_id: attendances.driver_id,
        driver_name: drivers.full_name,
        driver_code: drivers.driver_code,
        check_type: attendances.check_type,
        timestamp: attendances.timestamp,
        confidence_score: attendances.confidence_score,
        image_url: attendances.image_url,
        device_id: attendances.device_id,
        notes: attendances.notes,
        created_at: attendances.created_at,
      })
      .from(attendances)
      .leftJoin(drivers, eq(attendances.driver_id, drivers.id))
      .orderBy(desc(attendances.id));
  }

  async findByDriverId(driverId: number) {
    return this.drizzle
      .select()
      .from(attendances)
      .where(eq(attendances.driver_id, driverId))
      .orderBy(desc(attendances.id));
  }

  async create(data: RecordAttendanceDto) {
    const res = await this.drizzle.insert(attendances).values(data);
    const insertId = (res as any)[0]?.insertId;
    const rows = await this.drizzle.select().from(attendances).where(eq(attendances.id, insertId));
    return rows[0] || null;
  }

  async deleteOne(id: number) {
    const [res] = await this.drizzle.db.delete(attendances).where(eq(attendances.id, id));
    return (res as any).affectedRows as number;
  }

  async deleteRange(from?: Date, until?: Date) {
    const [res] = await this.drizzle.db.delete(attendances).where(and(
      from ? gte(attendances.timestamp, from) : undefined, until ? lt(attendances.timestamp, until) : undefined));
    return (res as any).affectedRows as number;
  }

  /** Inserts only if it changes the driver's state (no double check-in / check-out without check-in). */
  async recordTransition(dto: AutoAttendanceDto) {
    return this.drizzle.db.transaction(async tx => {
      const [driver] = await tx.select({ id: drivers.id }).from(drivers).where(eq(drivers.id, dto.driver_id)).limit(1).for('update');
      if (!driver) return { recorded: false, reason: 'unknown_driver', record: null };
      const [last] = await tx.select().from(attendances).where(eq(attendances.driver_id, dto.driver_id)).orderBy(desc(attendances.id)).limit(1);
      const inShift = last?.check_type === 'CHECK_IN';
      if ((dto.check_type === 'CHECK_IN') === inShift) return { recorded: false, reason: inShift ? 'already_in' : 'not_in', record: last || null };
      const [insert] = await tx.insert(attendances).values({ ...dto, notes: dto.notes || 'Tự động từ camera Raspberry Pi' });
      const [record] = await tx.select().from(attendances).where(eq(attendances.id, (insert as any).insertId));
      return { recorded: true, reason: null, record };
    });
  }
}
