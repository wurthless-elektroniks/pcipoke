/* everything the four files call elsewhere: nothing happens */
#include <stdint.h>
uint64_t TIMER_USEC = 1;
long rage128_census_draw(void) { return 0; }
long rage128_flush_lock(void) { return 0; }
long rage128_flush_unlock(void) { return 0; }
long rage128_gpu_2d_barrier(void) { return 0; }
long rage128_gpu_2d_blit(void) { return 0; }
long rage128_gpu_2d_copy(void) { return 0; }
long rage128_gpu_2d_fill(void) { return 0; }
long rage128_gpu_2d_fill_skip(void) { return 0; }
long rage128_gpu_2d_fill_tiled(void) { return 0; }
long rage128_gpu_2d_nb(void) { return 0; }
long rage128_gpu_2d_qaux(void) { return 0; }
long rage128_gpu_2d_qdone(void) { return 0; }
long rage128_gpu_2d_qskip(void) { return 0; }
long rage128_gpu_2d_rmw(void) { return 0; }
long rage128_gpu_2d_stage(void) { return 0; }
long rage128_gpu_2d_tiled_skip(void) { return 0; }
long rage128_gpu_2d_verify_bad(void) { return 0; }
long rage128_gpu_2d_verifying(void) { return 0; }
long rage128_gpu_capture_span(void) { return 0; }
long rage128_gpu_count_span(void) { return 0; }
long rage128_gpu_cpu_prim(void) { return 0; }
long rage128_gpu_czstage_grow(void) { return -1; } /* no GPU */
long rage128_gpu_czstage_quiesce(void) { return 0; }
long rage128_gpu_flush(void) { return 0; }
long rage128_gpu_stage_grow(void) { return -1; } /* no GPU */
long rage128_gpu_stage_idle(void) { return 0; }
long rage128_gpu_stage_quiesce(void) { return 0; }
long rage128_gpu_stage_read_barrier(void) { return 0; }
long rage128_gpu_submit_line(void) { return 0; }
long rage128_gpu_submit_point(void) { return 0; }
long rage128_gpu_submit_tri(void) { return 0; }
double rage128_mclk_hz(void) { return 90e6; }
long rage128_pm4_bus_read_block(void) { return 0; }
long rage128_pm4_bus_write_block(void) { return 0; }
long rage128_pm4_scratch_apply(void) { return 0; }
long rage128_pm4_scratch_hold(void) { return 0; }
long rage128_pm4_span_read(void) { return 0; }
long rage128_pm4_wb_handoff(void) { return 0; }
long rage128_synctel_2d_span(void) { return 0; }
long rage128_synctel_draw(void) { return 0; }
long thread_reset_event(void) { return 0; }
long thread_set_event(void) { return 0; }
long thread_wait_event(void) { return 0; }
uint64_t tsc = 1;
