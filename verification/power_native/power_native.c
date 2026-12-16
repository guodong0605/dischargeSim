/*
 * 混合电源模型的离线 CSV 接口，保留 Simulink GRT 原有的多速率调度。
 * 示例：power_native.exe input.csv output.csv，工作目录须独立且可写。
 * 输入每行仿真时间(s)、CS 和 PF1 至 PF10 的目标电流(A)，无表头。
 * 输出每行仿真时间(s)、11 路实际电流(A)、11 路运行模式编号、11 路端电压(V)。
 * 仅适用于 mix_power_supply_pf_cs 19.211 的生成代码。
 */
#include <math.h>
#define main grt_main
#define MdlOutputs set_reference_and_run
#define MdlUpdate update_and_record
#include "classic_main.c"
#undef MdlUpdate
#undef MdlOutputs
#undef main
extern void MdlOutputs(int_T tid);
extern void MdlUpdate(int_T tid);

enum { COILS = 11, STRIDE = 3000 };
struct Sample { double time, current[COILS]; };
static struct Sample *wave;
static size_t count, segment;
static FILE *output;
static double times[STRIDE], command[COILS * STRIDE], closed_loop[3 * COILS];

#ifdef STEP_CONTROL
/*
 * 分段仿真只在基本步开始前等待 Python。上一时刻的快、慢任务都已完成，
 * 求解器、整流器和电流调节器保持原状态，随后继续同一次 grt_main 调用。
 * 每段的首点与上一段末点共用，已经执行的电流指令不能被覆盖。
 */
static size_t active_end;

static void next_block(int first)
{
    if (!first) {
        if (fflush(output) || ferror(output)) exit(4);
        /* 每次暂停追加一个字节。Python 看到计数增加后才能读取本段结果。 */
        FILE *ready = fopen("ready.bin", "ab");
        if (!ready || fputc(1, ready) == EOF || fclose(ready)) exit(4);
    }
    size_t end;
    if (scanf("%zu", &end) != 1 || end >= count || (!first && end <= active_end)) {
        fprintf(stderr, "Missing or invalid block boundary.\n");
        exit(4);
    }
    FILE *block = fopen("command.bin", "rb");
    if (!block) exit(4);
    for (size_t row = first ? 0 : active_end + 1; row <= end; ++row) {
        if (fread(wave[row].current, sizeof(double), COILS, block) != COILS) {
            fprintf(stderr, "Missing command at row %zu.\n", row);
            exit(4);
        }
    }
    fclose(block);
    active_end = end;
}
#endif

/* 当前段的两个端点交给原 From Workspace 插值。3000 是生成代码列步长，
 * 并非输入文件的行数限制。这样可保留任意非均匀的关键时刻。 */
void set_reference_and_run(int_T tid)
{
    if (tid == 0) {
        DW_mix_power_supply_pf_cs_T *state = &mix_power_supply_pf_cs_DW;
        const double t = rtmGetT(mix_power_supply_pf_cs_M);
#ifdef STEP_CONTROL
        if (t == 0.0) next_block(1);
        else if (active_end + 1 < count && t > wave[active_end].time + 1e-12)
            next_block(0);
#endif
        if (t == 0.0) {
            for (int i = 2; i < STRIDE; ++i) times[i] = 4.0 + i;
            /* test_mode=1 选择原控制器电流内环，隔离旧场景的触发角。 */
            for (int i = 0; i < 3 * COILS; ++i) closed_loop[i] = 1.0;
            state->FromWorkspace1_PWORK.DataPtr = closed_loop;
            state->FromWorkspace_PWORK.TimePtr = times;
            state->FromWorkspace_PWORK.DataPtr = command;
        }
        while (segment + 2 < count && t >= wave[segment+1].time) ++segment;
        times[0] = wave[segment].time;
        times[1] = wave[segment+1].time;
        state->FromWorkspace_IWORK.PrevIndex = 0;
        for (int i = 0; i < COILS; ++i) {
            command[i * STRIDE] = wave[segment].current[i];
            command[i * STRIDE + 1] = wave[segment+1].current[i];
            command[i * STRIDE + 2] = wave[segment+1].current[i];
#ifdef STEP_CONTROL
            /* 整数拍上 t 可能比输入折点大几个浮点尾数，不读取尚未下发的斜率。 */
            if (segment == active_end)
                command[i * STRIDE + 1] = command[i * STRIDE];
#endif
        }
    }
    MdlOutputs(tid);
}

/* 基本步更新完成后，UnitDelay 中存的正是本步流过 11 绕组的电流。
 * 在更新前读取会把上一拍的反馈值当作本拍输出。 */
void update_and_record(int_T tid)
{
    /* MdlUpdate 也会推进仿真时钟。先保存本次采样时刻，再读取本次反馈。 */
    const double t = rtmGetT(mix_power_supply_pf_cs_M);
    MdlUpdate(tid);
    if (tid != 0) return;
    fprintf(output, "%.8f", t);
    for (int i = 0; i < COILS; ++i) {
        double actual = mix_power_supply_pf_cs_DW.UnitDelay_DSTATE[i];
        if (!isfinite(actual) || mix_power_supply_pf_cs_B.test_mode[i] != 1.0) {
            fprintf(stderr, "Invalid current or open loop at %.8f s, coil %d.\n", t, i);
            exit(3);
        }
        fprintf(output, ",%.12g", actual);
    }
    for (int i = 0; i < COILS; ++i)
        fprintf(output, ",%.0f", mix_power_supply_pf_cs_B.op_mode[i]);
    /* Simscape 按 Umes、Umes1、Umes10、Umes2 ... Umes9 的顺序排列端电压。 */
    static const int voltage_index[COILS] = {55, 56, 58, 59, 60, 61, 62, 63, 64, 65, 57};
    for (int i = 0; i < COILS; ++i)
        fprintf(output, ",%.12g", mix_power_supply_pf_cs_B.OUTPUT_1_0[voltage_index[i]]);
    fputc('\n', output);
}

static int read_command(FILE *input)
{
    char line[2048];
    size_t capacity = 0;
    while (fgets(line, sizeof(line), input)) {
        if (count == capacity) {
            capacity += 4096;
            struct Sample *next = realloc(wave, capacity * sizeof(*wave));
            if (!next) return 0;
            wave = next;
        }
        char *cursor = line, *end;
        wave[count].time = strtod(cursor, &end);
        double t = wave[count].time;
        if (cursor == end || !isfinite(t) || t > 4.0 ||
            (count == 0 ? t != 0.0 : t <= wave[count-1].time)) return 0;
        for (int i = 0; i < COILS; ++i) {
            if (*end != ',') return 0;
            cursor = end + 1;
            wave[count].current[i] = strtod(cursor, &end);
            if (cursor == end || !isfinite(wave[count].current[i])) return 0;
        }
        if (*end && *end != '\n' && *end != '\r') return 0;
        ++count;
    }
    return count >= 2 && !ferror(input);
}

int main(int argc, const char *argv[])
{
    if (argc != 3) return 2;
    FILE *input = fopen(argv[1], "r");
    if (!input || !read_command(input)) {
        fprintf(stderr, "Expected time (0..4 s) and 11 currents (A), row %zu.\n", count+1);
        return 2;
    }
    fclose(input);
    output = fopen(argv[2], "w");
    if (!output) return 2;
    char stop[64];
    snprintf(stop, sizeof(stop), "%.17g", wave[count-1].time);
    const char *args[] = { "power_native", "-tf", stop, NULL };
    int status = grt_main(3, args);
    free(wave);
    if (ferror(output) || fclose(output) != 0) return 3;
    return status;
}
