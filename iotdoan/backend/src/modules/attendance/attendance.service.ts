import { BadRequestException, Injectable, NotFoundException } from '@nestjs/common';
import { AutoAttendanceDto } from './dto/auto-attendance.dto';
import { AttendanceRepository } from './attendance.repository';
import { RecordAttendanceDto } from './dto/record-attendance.dto';

@Injectable()
export class AttendanceService {
  constructor(private readonly attendanceRepo: AttendanceRepository) {}

  async getAllAttendances() {
    return this.attendanceRepo.findAll();
  }

  async getByDriver(driverId: number) {
    return this.attendanceRepo.findByDriverId(driverId);
  }

  async recordAttendance(dto: RecordAttendanceDto) {
    return this.attendanceRepo.create(dto);
  }

  async autoAttendance(dto: AutoAttendanceDto) {
    return this.attendanceRepo.recordTransition(dto);
  }

  async deleteOne(id: number) {
    if (!await this.attendanceRepo.deleteOne(id)) throw new NotFoundException('Không tìm thấy lượt điểm danh.');
    return { deleted: 1 };
  }

  /** date = YYYY-MM-DD (Vietnam day) deletes that day only; no date deletes everything. */
  async deleteHistory(date?: string) {
    if (!date) return { deleted: await this.attendanceRepo.deleteRange() };
    const calendar = new Date(`${date}T00:00:00Z`);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(date) || !Number.isFinite(calendar.getTime()) || calendar.toISOString().slice(0, 10) !== date) {
      throw new BadRequestException('Ngày không hợp lệ. Sử dụng định dạng YYYY-MM-DD.');
    }
    const from = new Date(`${date}T00:00:00+07:00`);
    return { deleted: await this.attendanceRepo.deleteRange(from, new Date(from.getTime() + 86400000)) };
  }
}
