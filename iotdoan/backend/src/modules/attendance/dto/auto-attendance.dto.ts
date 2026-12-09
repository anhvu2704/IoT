import { IsIn, IsInt, IsNotEmpty, IsNumber, IsOptional, IsString, Max, MaxLength, Min } from 'class-validator';
import { ApiProperty, ApiPropertyOptional } from '@nestjs/swagger';

/** Sent by the Pi agent when it recognises a driver sitting down (CHECK_IN) or the seat stays empty (CHECK_OUT). */
export class AutoAttendanceDto {
  @ApiProperty({ example: 3 }) @IsInt() @Min(1) driver_id: number;
  @ApiProperty({ enum: ['CHECK_IN', 'CHECK_OUT'] }) @IsIn(['CHECK_IN', 'CHECK_OUT']) check_type: 'CHECK_IN' | 'CHECK_OUT';
  @ApiPropertyOptional({ example: 78.5 }) @IsNumber() @Min(0) @Max(100) @IsOptional() confidence_score?: number;
  @ApiProperty({ example: 'raspi_cam_01' }) @IsString() @IsNotEmpty() @MaxLength(100) device_id: string;
  @ApiPropertyOptional() @IsString() @MaxLength(255) @IsOptional() notes?: string;
}
