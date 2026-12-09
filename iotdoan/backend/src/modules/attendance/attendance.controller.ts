import { Controller, Get, Post, Delete, Body, Param, ParseIntPipe, Query } from '@nestjs/common';
import { ApiTags, ApiOperation, ApiQuery } from '@nestjs/swagger';
import { AutoAttendanceDto } from './dto/auto-attendance.dto';
import { AttendanceService } from './attendance.service';
import { RecordAttendanceDto } from './dto/record-attendance.dto';
import { DeviceOnly } from '../auth/auth.guard';

@ApiTags('Attendance - Điểm danh tài xế qua nhận diện')
@Controller('attendance')
export class AttendanceController {
  constructor(private readonly attendanceService: AttendanceService) {}

  @Get()
  @ApiOperation({ summary: 'Lịch sử tất cả các lượt điểm danh' })
  async getAll() {
    return this.attendanceService.getAllAttendances();
  }

  @Get('driver/:driverId')
  @ApiOperation({ summary: 'Lịch sử điểm danh theo tài xế' })
  async getByDriver(@Param('driverId', ParseIntPipe) driverId: number) {
    return this.attendanceService.getByDriver(driverId);
  }

  @Post('check-in')
  @DeviceOnly()
  @ApiOperation({ summary: 'Raspberry Pi / Model AI gửi kết quả điểm danh nhận diện khuôn mặt' })
  async checkIn(@Body() dto: RecordAttendanceDto) {
    return this.attendanceService.recordAttendance(dto);
  }

  @Post('auto')
  @DeviceOnly()
  @ApiOperation({ summary: 'Agent Pi tự điểm danh khi nhận ra tài xế ngồi vào / ghế trống lâu (bỏ qua nếu không đổi trạng thái)' })
  async auto(@Body() dto: AutoAttendanceDto) {
    return this.attendanceService.autoAttendance(dto);
  }

  @Delete()
  @ApiOperation({ summary: 'Admin xóa lịch sử điểm danh (?date=YYYY-MM-DD: chỉ ngày đó; không có: toàn bộ)' })
  @ApiQuery({ name: 'date', required: false, type: String })
  async deleteHistory(@Query('date') date?: string) {
    return this.attendanceService.deleteHistory(date || undefined);
  }

  @Delete(':id')
  @ApiOperation({ summary: 'Admin xóa một lượt điểm danh' })
  async deleteOne(@Param('id', ParseIntPipe) id: number) {
    return this.attendanceService.deleteOne(id);
  }
}
