# UV-K10 Pro 固件框架与地址分布

> 目的：固化 **Overlay App 槽位地址分布**、**原厂资源地址**、**整体框架原理**，作为从零设计的系统级参考。
> 与 `k10-capabilities.md`（子系统 API、内存地址分配）互补。
> 框架部分为结构性事实（来自源码通读）；除已注明者外不再逐条标行号。

---

## 一、Overlay App 分布地址（46 槽）

**槽区**：外置 NOR `0x1A2000–0x1FE000`，共 **46 槽 × 8 KiB（0x2000）**。

```
APP_SLOT_BASE(n) = 0x1A2000 + n × 0x2000     （n = 0..45）
```

| 槽号 | 基址 | 用途 |
|---|---|---|
| 0–44 | 0x1A2000 / 0x1A4000 / … 递增 0x2000 | 通用 App 槽（SystemInfo=槽 0 @0x1A2000、SW Radio=槽 1 @0x1A4000…） |
| 45 | **0x1FC000** | K10 中文字库槽（`K10Font`：头 name="K10Font"，代码区放索引表，资产区放字形；与固件内 `ZH_FONT_CODE_CRC/ASSET_CRC` 绑定） |

**槽内布局**（每槽 8 KiB）：

| 槽内偏移 | 大小 | 内容 |
|---|---|---|
| +0x000 | 64 B | **FAP1 头**：magic "FAP1"（0x31504146）、hdr_version=1、abi_major=1、api_min≤4、code_size≤0x1000、code_crc32(zlib)、entry_off（偶数 Thumb）、flags（COMMITTED/SCREEN_SAVER/EXIT_TO_MAIN/SAVE_SCREEN，shortcut<<8）、name[16]@20、version[16]@36、link_vma@52（必须=0x20000280）、required_caps@56、asset_size@60、asset_crc16@62 |
| +0x040 | 16 B | tagged 配置（擦槽时可保留） |
| +0x050 | — | 属主名 |
| +0x100 | ≤3,840 B | 资产区（asset_crc16 校验） |
| +0x1000 | ≤4 KiB | 代码（code_crc32 校验；载入 0x20000280 执行，该内存=NOR 驱动扇区缓存，App 运行期禁写 NOR 主阵列） |

**装载/退出**：验头 → 资产 CRC → 清 4KB → 载代码 → 代码 CRC → DSB/ISB → `entry(&app_api)`；退出时回写 SAVE_SCREEN、补提交配置。**resume**：安全寄存器 1（物理 0x1000，1 KiB）开头的 journal（magic "RSJ1"，预留 512B，≥2s 一条）记录掉电前槽位，上电校验后自动重启 App；App↔固件切换用 RAM 信箱 handoff（≤32B，8 跳×300ms 防死循环）。

**相关地址**（多启动/配置，本项目 K10 版默认停用多启动，但 BankMap 挪配置仍生效）：

| 地址 | 用途 |
|---|---|
| 0x0C0000–0x0C2000 | 逻辑配置区（逻辑地址 <0x20000 的读写经 BankMap 映射到 +0xC0000，保护原厂区） |
| 0x0D0000 | 镜像：按字段从原厂校准（0x020000）生成的派生镜像+标志，**不可反向整块覆盖原厂校准** |
| 0x0E0F00 | 时区（magic "TZ"，1B 半小时步进，默认 UTC+8） |
| 0x0E0F10 | Si4732 REFCLK 校准（magic "SI"，31130..34406，默认 32768） |
| 0x100000–0x102000 | 多启动 A/B 标志扇区 |
| 0x102000–0x182000 | 多启动槽 1–4（每槽 128 KiB，可放整套 K10 固件） |
| 0x182000–0x1A2000 | 配置 bank 3/4（各 64 KiB） |

---

## 二、原厂资源地址（外置 NOR）

普通串口可读窗口 **[0, 0x1FF000)**（4096 B×511 扇区）；0x1FF000 之后（含原厂启动数据）不在窗口内。逐机需备份核对，下表为原厂布局：

| 地址 | 原厂用途 |
|---|---|
| 0x000000–0x010000 | 原厂普通信道，64 B/条（K8/CPS 口径 999 条） |
| 0x010000 | 14 个 VFO 记录 |
| 0x011000 | 信道/VFO 属性（1,031 条小端 0x0007 形态，2,062 B） |
| 0x013000 | 设置（版本+默认设置，#202 扇区口径） |
| 0x015000 | A/B 状态 |
| 0x016000 | 扫描表 |
| 0x01A000 | 联系人 |
| 0x01E000 | APRS 配置 |
| **0x020000–0x021000** | **单机校准（4 KiB）**：静噪 7 组参数起于 +0；功率等从 **+0xA8**；电池 ADC 表 **+0x118**。只读原件，派生值写 0x0D0000 镜像 |
| 0x021000–0x030000 | APRS 日志等（0x022000 起），其余未全解 |
| 0x030000–0x050000 | 原厂开机图 0x045000 起 1,032 B（整扇区保留） |
| 0x050000–0x0B0000 | 字库/资源：ASCII 字形 0x056300 / 0x056600，GB2312 0x056C00；**SSB 补丁 0x0A0000–0x0A3DD8（15,832 B）**；与数字、图标相邻 |
| 0x0B0000–0x100000 | 社区原厂样本呈空白，逐机验空 |
| 0x1FF000–0x200000 | 原厂启动数据（104 B，与 BL 末页的 104 B 分属不同芯片）；**读窗之外** |
| 0x200000–0x400000 | 若为 25Q32 的后半片，用途/容量未验证（驱动无 JEDEC 读取） |

**片内 Flash**：0x08000000–0x08002000 Bootloader（8 KiB，末页 0x08001F00 起 104 B 设备相关数据）；0x08002000–0x08020000 应用（首两字 = MSP 0x2000xxxx、复位向量 0x0800xxxx）。原厂英文应用 118,956 B（MSP 0x20003E20）、中文 8.01.49 应用 120,812 B（MSP 0x20003F20）——**固件不得超过 120 KiB 窗口**。

---

## 三、整体框架原理（运行模型）

### 3.1 启动流程

```
BL(8K, 复位时采样 PTT) → 应用 Reset_Handler → SystemInit(HSE 16M×3=48MHz)
→ Main():
   STACK 水印 → SYSTICK(10ms) → BOARD_Init(全部引脚/外设)
   → UART_Init + VCP_Init(D+ 拉低重枚举 USB)
   → BK4819_Init → SETTINGS_InitEEPROM(配置加载/迁移)
   → SETTINGS_LoadCalibration(0x020000 原件 → 派生镜像) → K10_Clock_Init(LSE/时区)
   → RADIO_ConfigureChannel(0/1) → RADIO_SelectVfos → RADIO_SetupRegisters
   → 电池采样 → BOOT_GetMode(PTT/F_LOCK) → overlay resume(RSJ1)
   → UI_DisplayWelcome(2.55s 开机屏) → RADIO_SetupRegisters(再上射频)
   → 进入主循环
```

### 3.2 主循环与调度（单线程 + 节拍）

```
while(1) {
    APP_Update();                    // 显示刷新/状态机推进
    if (gNextTimeslice) {            // 10ms 节拍
        APP_TimeSlice10ms();         // 键盘扫描、GPS/BLE/电池服务、扫描、省电
        if (gNextTimeslice_500ms)    // 500ms 节拍
            APP_TimeSlice500ms();    // 电池读数、顶栏/主页慢刷、计时器
    }
}
```

- 事件驱动靠**全局请求标志**：`gUpdateDisplay`（整页重画）、`gUpdateStatus`（只刷状态行）、`gFlagReconfigureVfos`（射频重配）等，由任意代码置位、主循环消费。
- 每个页面自持状态；频谱/App 等全屏页自带循环（此时仍由 SysTick 兜底电源开关检测）。

### 3.3 显示管线

- `gScreenToDisplay` 当前页 + `UI_DisplayFunctions[]` 派发表 → `GUI_DisplayScreen` 整页分发（MAIN/MENU/FM/SCANNER/…）。
- 三级刷新：状态行 `UI_DisplayStatus`（gStatusLine）→ 整页 `ST7565_BlitFullScreen`（FB0..6→硬件行 1..7）→ 双守页 `ST7565_BlitFullScreenDualVfoTightTop`（FB0→硬件行 0、FB1..7→1..7）。
- 小字统一走 5px 字体渲染器（u8g2 字体格式自解码），微字 3x5 与 overlay `print_tiny` ABI 共存；中文走 K10 外置字库（GB2312，槽 45）。

### 3.4 无线状态机与 VFO 模型

- `gCurrentFunction`：FOREGROUND / POWER_SAVE / TRANSMIT / RECEIVE / …；收发切换统一走 `FUNCTION_Select`。
- 双 VFO：`gEeprom.VfoInfo[2]` + `ScreenChannel/TX_VFO/RX_VFO`；双守/跨段由 `DUAL_WATCH`/`CROSS_BAND_RX_TX` 配置表达，`gRxVfoIsActive` 决定活动 VFO；`gBackup_CROSS_BAND_RX_TX` 在信道扫描时保留跨段上下文。
- 频率变更 → `gFlagReconfigureVfos` → `RADIO_SetupRegisters(true)` 重配 BK4829（滤宽/AGC/亚音/PA 一次完成）。
- 计时：`gTxTimerCountdown_500ms`（TOT）、收发计时（500ms tick）。

### 3.5 按键

- 每 10ms `KEYBOARD_Poll`（列扫+防抖，连续 2 次一致才采信）→ 状态机 `gKeyReading0/1`/`gDebounceCounter` 区分短按/长按/连发 → F 键组合 + 侧键动作表（ACTION_*）分发；串口可注入按键事件。

### 3.6 设置与持久化

- 全部配置集中在 `gEeprom` 结构；改动置 `gFlagSaveSettings`，由主循环写外置 NOR 逻辑配置区（经 BankMap → 物理 0x0C0000）；**写前读整扇区 RMW，仅必要时擦除**。
- 校准原件 0x020000 只读；派生镜像 0x0D0000 按字段生成。

### 3.7 端口与协议

- USB CDC / USART1(K口) / BLE 三端口共用 `UART_HandleCommand` 分发；K5 帧（XOR Obfuscation + CRC-XMODEM）与 K10 stock 帧（CRC-8408，plain/XOR 两变体）双方言；命令表见 `k10-capabilities.md` §3.3。BLE 只是透传，鉴权=0x02BC 握手会话。

### 3.8 音频

- BK4819 内置音频链 → GPIO2 切音频路径 → PA6 功放；提示音由 BK4819 频率合成（`AUDIO_PlayBeep`）；VOX；发射语音电平 REG_64（语音条/示波数据源）。

### 3.9 低功耗

- FUNCTION_POWER_SAVE 空闲档（关 RX 间歇监听）；K10 关机=外设全下电+STOP 等 PB7+复位（`board.c:289-390`，见能力手册 §2）。

---

## 四、从零设计时的取舍清单

1. **必须遵守的硬约束**：应用链接 0x08002000 / ≤120 KiB；overlay 装载地址 0x20000280=扇区缓存共用；DFU 协议（Bootloader 不动）；校准原件只读、派生镜像另址；PB7/PTT/复位进 DFU 的开关机约定。
2. **建议重新设计的自由度**：显示管线（可留三级刷新模型）、按键状态机、命令协议子集（支持 0x02BC/0x02C3 + 0x0514/0x051B/0x051D 即可兼容主流工具）、App ABI（采用 FAP1 + 0x20000280 则 46 槽生态继续可用）。
3. **待上机验证**（设计前置）：NOR 容量（JEDEC）与 0x200000 后半；K10 是否实装 BK1080；Si4732 天线切换走线；K 口插座与 GNSS 共享细节；射频指标。
