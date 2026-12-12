# UV-K10 Pro 平台能力手册

> 目的：为「从零重写固件」记录这块板的全部可调用能力——每个子系统怎么上电、怎么初始化、对外 API、协议细节与坑。
> 事实出自参考实现（标注 `文件:行号`）；代码未体现之处明确标注「未体现」。

## 0. 必须保留的工具

| 工具 | 用途 | 状态 |
|---|---|---|
| **`tools/k10_flash.py`** | DFU 刷写主固件（PTT+开机进 Bootloader，38400 波特，USB 36B7:0001）。帧格式/命令语义以该文件为准 | **必须保留（已入库）** |

> 随固件配套的只读备份与构建自检工具不在本仓库内；协议分别记录于本文 §3.3 与 §4。

重写固件时只要 Bootloader（0x08000000–0x08002000，8 KiB 原厂驻留）不动、应用仍链接在 0x08002000、DFU 协议不变，刷机工具链就继续可用。

---

## 1. 板级总览

- **MCU**：PY32F071C1BT6（Cortex-M0+），128 KiB 内部 Flash / 16 KiB SRAM；HSE 16 MHz ×3 = 48 MHz（`Core/CMakeLists.txt:29`，`HSE_VALUE=16000000U`）。
- **内存布局**：Bootloader 0x08000000–0x08002000（8 KiB，驻留原厂）；应用 0x08002000–0x08020000（120 KiB）；SRAM 0x20000000–0x20004000（16 KiB），overlay App 装载地址 0x20000280（`Core/py32f071xb.ld:194-234`）。
- **关键引脚速查**（出自板级驱动代码）：

| 外设 | 引脚 |
|---|---|
| 外置 NOR SPI2 | SCK PA0 / MOSI PA1 / MISO PA2 / CS PA3 |
| LCD SPI1 | SCK PA5 / MOSI PA7 / CS PB2 / D(C) PF2 |
| RGB 背光 | 红 PB6 / 绿 PA15 / 蓝 PB5；键灯+背光电源 PA13 |
| BK4829 三线 | SCL PF5 / SDA PF6 / CS PF9 |
| 短波/广播软 I²C | SCL PB8 / SDA PB9 |
| GNSS / K口 | USART1 PA9(TX)/PA10(RX)，GNSS 9600 / 写频 38400 |
| BLE | USART3 PB10(TX)/PB11(RX) 115200 |
| 键盘列 | PF8 / PB4 / PB3 / PA14 |
| 键盘行（含侧键） | PB15 / PB14 / PB13 / PB12 / PA8 |
| PTT | PC13（低有效） |
| 电源开关 | PB7（高=on，下拉） |
| 扬声器功放 | PA6 |
| USB | PA11/PA12（D−/D+），全速 CDC |
| 电池 ADC | PB0/ADC_IN8；音频采样 PB1/ADC_IN9 |

### 1.1 内存地址分配（设计预算）

**内部 Flash（128 KiB）**

| 区间 | 容量 | 用途 |
|---|---:|---|
| 0x08000000–0x08002000 | 8 KiB | 原厂 Bootloader（驻留，勿动；末页 0x08001F00 起有 104 B 设备相关数据） |
| 0x08002000–0x08020000 | 120 KiB | 应用窗口：向量表在最前（0x08002000=MSP 初值、0x08002004=复位向量），其余为代码/常量 |

**SRAM（0x20000000–0x20004000，16 KiB）**

| 区间/对象 | 大小 | 用途与约束 |
|---|---:|---|
| 0x20004000 | — | 主栈顶（MSP 初值，向下生长） |
| 0x20000280–0x20001280 | 4 KiB | **固定锚点**：overlay App 装载基址；同一块内存即 NOR 驱动的 4 KiB 扇区缓存（`.bss.mb_workspace`）——App 执行期间禁止写外置 NOR 主阵列，这是硬约束 |
| 0x20000000–0x20000280 | 640 B | 启动数据段与早期 .bss |
| gFrameBuffer[8][128] + gStatusLine[128] | 1,152 B | 显示帧缓冲（8 行全幅）+ 状态行 |
| USART1 DMA 环 | 256 B | GNSS（9600）/K 口写频（38400）共用 |
| BLE USART3 DMA 环 | 256 B | 蓝牙接收 |
| VCP RX 环 | 256 B | USB CDC |
| 其余 | — | EEPROM 镜像结构 gEeprom、各协议状态机、无线状态等 |

预算参考（同规格全功能组合的参考实现实测——双守/单守 R7 主页、频谱、APRS、GPS、BLE、Si4732、46 槽 App、USB）：SRAM **12,704 B / 16 KiB（78%）**、Flash **121,724 B / 120 KiB（99%）**。重写时 overlay 基址 0x20000280 与「App 内存即扇区缓存」两项为必须遵守的架构约束；其余符号地址以构建 map 为准。片外 NOR 分区表见 `k10-framework.md` §二。

---

## 2. 电源、软关机与进入 DFU

**事实**（`App/board.c:289-390`）：

- K10 的电源开关**不切断 MCU 供电**：PB7 高电平=on（带下拉，`board.c:115-118`）。
- 「关机」= 关背光/功放/RGB/射频外设（`K10_AllGpioOff`，BK4829 GPIO5/6 断 BLE/GPS 电）→ BK4819_Sleep → 清屏 → **强制复位除 RTC/PWR/SYSCFG/DBG 外的全部外设** → 把除「键灯/功放保持拉低、PB7 保持输入」外的所有引脚设为模拟态（防馈电）→ 进 STOP（低功耗调节器 + SLEEPDEEP + WFE 等 PB7 上升沿 EXTI 事件）。
- PB7 上升后需**连续 7 次（每 10ms）读到 on** 才执行 `NVIC_SystemReset()`——**复位就是为了让 Bootloader 采样 PTT**：按住 PTT 上电/复位即进 DFU。不实现 PB7 检测的固件只能拔电池复位。
- 主循环每 10ms 查 `gK10OffTicks`（SysTick 累计 7 次 10ms off 即关机）；频谱/App 等自带循环的页面 300ms 后由 SysTick 兜底关机（`board.c:382-410`）。
- PC14/PC15（RTC 晶振）在关机流程中**不得改动**（`board.c:333`）。

**重写要点**：`BOARD_K10_PowerOff` 的 GPIO 卫生（模拟态防馈电）、STOP+WFE、7 次去抖、复位进 BL 的约定，全部要原样保留。

**救援提示（固件异常时进 DFU）**：取下电池并拔 USB 等 30 秒 → 电源开关先拨到 ON → 按住 PTT → 装电池 → 插 USB，认准 0x02C0 信标帧。

---

## 3. 串口链路与刷写协议（USB CDC）

### 3.1 USB CDC

- 全速 CDC：IN 0x81 / OUT 0x02 / INT 0x83，MPS 64（`App/usb/usbd_cdc_if.c:5-7`）。
- 应用固件 VID/PID = **36B7:FFFF**；Bootloader（DFU 态）= **36B7:0001**（`driver/vcp.c:35-41`）。
- `VCP_Init` 强制复位 USBD 并把 D+ 拉低 50ms 再释放，强制主机重枚举——**Bootloader 残留 36B7:0001 时必需**（`vcp.c:30-60`）。
- RX：256B 环形缓冲，USB ISR 写入；主循环 `UART_ServiceCommands` 轮询 USB/UART/BLE 三端口（`app/uart.c:1990-2005`）。

### 3.2 DFU 刷写协议（Bootloader，PTT+开机）—— 对应 `tools/k10_flash.py`

帧格式：`AB CD <len16LE> <xor16(payload + crc16-8408LE)> DC BA`
- XOR16 表 = `16 6c 14 e6 2e 91 0d 40 21 35 d5 40 13 03 e9 80`（与固件 K5 帧 Obfuscation[16] 相同，`app/uart.c:197-200`）。
- CRC-16/X25（反射 0x8408，init 0xFFFF，取反），只算未加密 payload。

| 步骤 | 命令 | 内容 |
|---|---|---|
| 信标（BL→主机） | **0x02C0** | ≥36B：UID@4..20（16B）、BL 版本@20..36（如 "8.01.10"），周期广播 |
| 握手（主机→BL） | **0x02D8** | `[u16 cmd][u16 len=4][BL 版本前 4 ASCII]`；见信标即发、共发 3 次 |
| 写页（主机→BL） | **0x02C1** | `[u16 cmd][u16 268][u32 x4 会话][u16 page][u16 pages][u32 0][256B 数据]`；应用窗 0x08002000–0x08020000，页 256B，短页补 0x00 |
| 页 ACK（BL→主机） | **0x02C2** | page@8、status@10（0=成功）；每页失败重试 5 次；断线后 `--x4/--start-page` 续写 |

- 会话 `x4` = Unix 时间 ×100；镜像校验：向量[0]（MSP）必须落在 0x20000000 段、复位向量必须落在应用窗内。
- 实测：121,724 B / 476 页 / 5.8s / 无重试（本机首刷通过）。

### 3.3 正常模式只读协议（原厂/自研固件通用）—— 对应 `tools/k10_backup.py`

- 帧：`AB CD <len16LE> <cmd16LE> <plen16LE> <payload> <crc16-X25(body)> DC BA`；回包 footer 固定 `FF FF DC BA` 占位（`k10_backup.py:90-92`）。
- 握手 0x02BC→0x02BD（52B，版本 "8.xx.xx"）；读块 0x02C3→0x02C4（128B/块，窗口 [0,0x1FF000)）；0x1FF000 之后（含启动数据扇区）与 MCU 内部 Flash 不在协议窗口。
- 应用固件侧的完整命令集见 `app/uart.c`（0x02BC 握手写 RTC、0x02D7 校准会话、0x02C3 物理读、0x02CF RSSI、0x02C7/0x02C9 校准调谐/发载、0x02D9/0x02DB Si4732、0x0514/0x051B/0x051D K5 会话/EEPROM、0x0730..0x0761 App 槽位管理等），回包上限 144B。

---

## 4. 外置 SPI NOR（PY25Q16，2 MiB）

- **总线**：SPI2 + DMA1（读 CH4/写 CH5），Mode3，256B 页、4KB 扇区（`driver/py25q16.c:38-45,138-186`）。K10 初始化先发 0xAB 退出 Deep Power-Down（`:315-326`）。
- **BankMap**（K10）：逻辑地址 <0x20000 → 物理 +0xC0000（配置区挪走，保护原厂信道区）；≥0x20000 直读（`:106-120`）。物理直访问另有 `*Physical` 系列 API。
- **写路径**：整扇区读入 4KB `SectorCache` 做 RMW，仅当出现 1→0 不可满足时才擦除重编（`:436-483`）。任何绕过驱动的擦写后必须 `PY25Q16_InvalidateCache()`。
- **约束**：SectorCache 就是 overlay App 的 4KB 执行内存（`.bss.mb_workspace`）——**App 运行期间禁止写 NOR 主阵列**（见 §11）。DMA 访问需 `DMA_BARRIER()` 且 TC 后延时排空 FIFO（`:63-69,687-714`）。
- **未验证事项**：驱动无 JEDEC(0x9F) 读取；板载到底是 25Q16(2MB) 还是 25Q32(4MB)、0x200000 以后的内容，逐机待验。
- 片外布局速查：原厂信道/设置/校准（0x020000）/开机图（0x045000）/字库与 SSB 补丁（0x050000–0x0B0000）/多启动槽/46 个 8KB App 槽（0x1A2000–0x1FE000）/K10 字库槽 45（0x1FC000）。

---

## 5. RTC 时钟（`app/k10_clock.c/.h`）

- **硬件**：MCU 内建 RTC + 32.768kHz LSE，1Hz 计 UTC Unix 秒；备份域带电池，STOP 关机持续走。
- **初始化**：`main.c` 在校准加载后调 `K10_Clock_Init`——读 NOR 0x0E0F00 时区（magic "TZ"，半小时步进，默认 UTC+8）；若 RTC 已在 LSE 上则保持运行，否则备份域复位 + 开 LSE（约 2s 超时放弃，`gRtcOk=false`）。
- **API**：`K10_Clock_Utc`（双读一致）、`Valid`（≥2024-01-01）、`Local/ToLocal`、`SetUtc`（须等 RTOF + 解写保护）、`FromHost`（钳位）、`Split`（民用历）、时区编辑屏四函数。
- **同步源**：①菜单手输；②写频握手时间戳（0x0514 / 0x02BC）；③GPS RMC 每 500ms 比较，差 >2s 写 RTC。
- **坑**：无 LSE 时 `Utc()` 恒 0 且 `SetUtc` 无效；时区只支持半小时步进，改动由 500ms tick 持久化到 NOR。

---

## 6. GNSS（`app/k10_gps.c/.h`）

- **硬件**：CASIC AT6558 级模块；**电源=BK4829 GPIO6**（REG33 位控制）；NMEA 走 **USART1 PA9/PA10 @9600**（实测 115200 只收 0x00）；RX 用 DMA1 CH2 循环 256B 缓冲——**与 K 口写频共用同一 USART/DMA**。
- **互斥**：GPS 开 → USART1 全体切 9600，K 口 38400 写频协议不可用；GPS 关 → 恢复 38400。上电后 1s 发一次 `$PCAS03,1,1,1,0,1,1,1,1*03`（关 GSV，防 9600 带宽占满）。
- **数据流**：无中断，纯轮询——`APP_TimeSlice10ms → K10_GPS_Service10ms`：按设置开关电源/切波特 → 排空 DMA 环 → 行解析（只认 RMC/GGA，异或校验，跳过 $GN/$GP/$BD 前缀）。
- **API**：

| API | 用途 |
|---|---|
| `K10_GPS_State()` | GPS_OFF / STARTING / SEARCHING / LOCKED（fix 且 1.5s 内有 GGA） |
| `K10_GPS_HasFix()` | RMC 'A' 且 1.5s 新鲜度 |
| `K10_GPS_AprsPos(buf,buf)` | 截取 RMC → "ddmm.mmN"/"dddmm.mmE"（APRS 信标） |
| `K10_GPS_Pos / ParseAprs` | "ddmm.mmX" ↔ 微度换算 |
| `K10_GPS_Utc / Epoch` | RMC UTC / Unix 秒（y<2024 拒绝） |
| `K10_GPS_SetPhonePos / AppPos` | BLE 手机位置兜底；输出厘角秒给 App |
| `K10_GPS_Page / PagePower / SetEnabled / Service10ms` | 状态页 / 临时供电 / 开关 / 10ms 服务 |

- **坑**：与写频口互斥是结构性约束（共享 USART1+DMA CH2）；深睡唤醒前强制断电；PCAS03 只发一次无重试。

---

## 7. 蓝牙 BLE（`driver/k10_ble.c/.h`）

- **硬件**：透传模块（PhyPlus 类），手机侧服务 **FF12**（FFF2 write / FFF3 notify），勿碰 5833FF01 OTA 服务；**电源=BK4829 GPIO5**；USART3 PB10/PB11 @115200，RX=DMA1 CH6 循环 256B。上电时序代码未体现（模块自行上电后发 0x0320）。
- **模块↔MCU 帧**：`AB CD len16 payload crc16-8408 DC BA`（与主机协议同构）：
  - 模块上电 → `0x0320`（16B 版本 + 6B 地址）→ MCU 回 `0x0321` + 蓝牙名（示例 "UV-K10Pro-Dondji"，可自定义）；
  - `0x0323` 链路态（1 连接/0 断开）→ `gBleLinked`、状态栏图标；断链自动结束写频会话。
- **鉴权**：模块只是透传——手机走 BLE 发的仍是 K10/K5 双方言协议帧；`0x02BC` 握手置会话标志+时间戳（写 RTC、收手机位置），频道读 0x02C3 须已握手，频道写 0x02C5 还须菜单开关 `MENU_K10_PROGRAM` 且非 TX 未锁；APRS 转发帧 0x02E1 须已连接。
- **限流（重要）**：模块处理手机写入期间会丢 MCU 下行字节 → 回复须等 RX 静默 30ms 且帧间隔 ≥70ms，队列满直接丢弃等上层重试；模块约 16 帧/s 上限（31 帧/s 会断链）——大批量数据用 5×32B/帧、每 50ms 一帧。
- **API**：`K10_BLE_SetEnabled / IsEnabled / Linked / SendFrame / Service10ms / Crc8408`。

---

## 8. 短波与广播（Si4732 / BK1080）

- **总线**：两芯片共享 PB8/PB9 **软 I²C**（5µs 位延时）；Si4732 地址 0x22写/0x23读；BK1080 地址字节 0x80。**无硬件仲裁，软件互斥**：Si4732 上电前必须 `FM_TurnOff()`（BK1080 广播路径）。
- **Si4732**（`driver/si4732.c/.h`）：
  - `SI4732_Detect()`：上电 + GET_REV（rev[1]==0x20）探测后断电，结果缓存（−1 未知 / 0 无 / 1 有）——**板上是否实装 Si4732 必须先探测**；
  - `PowerUp(mode, refclk)`（0=FM / 1=AM；GPO2=AM/SW 天线切换：AM/SSB 拉高、FM 拉低）、`SetProperty`、`Tune(f10)`（10Hz 单位）、`Rsq`（RSSI/SNR）、`Io`（裸命令，给 overlay App）、`PowerDown`；
  - **SSB 补丁**：15832B 存于片外 NOR **0x0A0000**，按 8B 记录逐条发送、每条独立 CTS；快路径临时把 PB8/PB9 切硬件 I²C1(400kHz)，失败回退软 I²C 并**断电重上电后从 0 重发**（中断后芯片可能已消费部分字节）；
  - SSB 模式函数 0x31（c[1] bit7=USB / bit6=LSB，BFO=属性 0x0100）；AM 带宽属性 0x3102（6/4/3/2/1/1.8/2.5kHz）、SSB 0x0101（1.2/2.2/3/4/0.5/1kHz）；步进 FM 10k..1M / AM 1k..100k / SSB 10Hz..5k；REFCLK 校准存 NOR 0x0E0F10（magic "SI"，默认 32768）。
  - 冷启动（探测）约 0.5–0.8s（CTS 超时 800ms）。
- **BK1080**（`driver/bk1080.c`，FM 广播）：开机 `BK1080_Init0()` 置断电态；FM App 驱动 `Init/SetFrequency/Mute/GetFrequencyDeviation`；波段 {875-1080, 760-1080, 760-900, 640-760}。K10 板是否实装 BK1080 **代码未体现**（Init0 无条件调用）。

---

## 9. 射频 BK4829（`driver/bk4829.c`，文件名 bk4819.c/.h）

- **三线 bitbang**：CS PF9 / SCL PF5 / SDA PF6；写：CS↓→8bit 寄存器→16bit 数据→CS↑；**读：寄存器号|0x80，SDA 转输入并使能内部上拉，每 bit 3×SHORT_DELAY 采样**（K10 板 SDA 上升慢，1×延时丢位——会毁掉 RSSI 与 RMW，`:224-229`）。
- **常用寄存器**：RSSI=REG_67&0x1FF（dBm=rssi/2−160，K10 每频段偏移 gK10RssiOffset=160）；VoiceAmplitude=REG_64；GPIO 锁存 REG_33（位=0x40>>Pin）——**K10 上 GPIO5=BLE 电源、GPIO6=GPS 电源**（不是 LED！）；音频路径 GPIO2；频率 REG_38/39；带宽 REG_43；AGC REG_7E<15>；PA REG_36；静噪 REG_78/4D/4E/4F。
- **RGB 联动**：红 PB6/绿 PA15/蓝 PB5 是纯 GPIO；`K10_RgbState` 合成优先级 TX红 > RX绿 > `gSetting_k10_rgb` 七色，0x80=背光（`bk4829.c:488-516`）。
- **坑**：名字带 4819 实为 BK4829（带宽在 REG_43，不是 K5 的 REG_31）；AirCopy 仅 1200bps FSK 可用；REG_30/47 写值缓存去重。

---

## 10. 键盘与 PTT（`driver/keyboard.c`）

- **矩阵**：4×5——列 PF8/PB4/PB3/PA14 推挽（闲时全高），行 PB15/14/13/12+PA8 上拉输入；**全列高时 PB15/PB14/PB13 即侧键 SIDE2/SIDE1/信标键**；PTT=PC13 低有效。
- **扫描**：每列拉低 + 8 次×10µs 采样、连续 2 次一致才稳定；信标键 PB13 会在扫数字列时被误读成 4/5/6/0，须单独记录并跳列。
- **键值**：采用原厂码表（10=MENU 11=UP 12=DOWN 13=EXIT 14=* 15=F）；A/B、V/M、BAND 三键带 `K10_EXTRA_FLAG 0x80`（modal 页面过滤为 INVALID 并补 KEY_PTT）。
- 长按/重复计数在 app 层（`gDebounceCounter`）；串口可注入按键（`gKeyFromSerial`）。

---

## 11. 显示 / 背光（`driver/st7565.c`、`backlight.c`）

- **LCD**：ST7565 类 128×64，SPI1 PA5/PA7 + CS PB2 + A0 PF2。帧缓冲 `gFrameBuffer[FRAME_LINES][128]`：本工程 FRAME_LINES=8——常规页用行 0..6（硬件行 1..7）+状态行（硬件行 0）；双守页全 8 行直映（`ST7565_BlitFullScreenDualVfoTightTop`，FB 行 0→硬件行 0）。blit 映射细节见 `driver/st7565.c` 的 `ST7565_BlitScreen`（0=状态行，1..7=帧行，8=全屏）。
- **背光/RGB**：K10 上**纯 GPIO 开关、无 PWM**（红 PB6/绿 PA15/蓝 PB5，键灯+背光电源 PA13；DMA PWM 会闪且可闻，`bk4829.c:483-487`）。`BACKLIGHT_TurnOn/Off` 走 `K10_RgbState(0x80,…)`；BLTime 1..60=5s×值、61=常亮；直接写 GPIO 会破坏 TX/RX 优先级状态机。
- 休眠：`ST7565_ShutDown()`（Sleep 特性开启时关机调用）。

---

## 12. Overlay App ABI（`apps/app_api.h`、`app_overlay.c/.h`）

- **槽位**：片外 0x1A2000 起，46 × 8KB；槽内布局 64B FAP1 头 + 16B 配置 + 属主名 + ≤3840B 资产 + ≤4KB 代码；槽 45 = K10 中文字库。
- **FAP1 头**（64B 小端）：magic "FAP1"、hdr_version=1、abi_major=1、api_min≤4、code_size≤0x1000、code_crc32、entry_off（偶数 Thumb）、flags（COMMITTED/SCREEN_SAVER/EXIT_TO_MAIN/SAVE_SCREEN|shortcut<<8）、name/version[16]、link_vma、required_caps、asset_size/asset_crc。
- **装载**：头校验 → `link_vma == OverlayBuffer()` → 资产 CRC → 清 4KB → 载代码 → 代码 CRC → DSB/ISB → `entry(&app_api)`；装载地址 **0x20000280**；**App 运行期间禁写 NOR 主阵列**（执行内存就是 NOR 驱动的 4KB 扇区缓存；配置提交在退出后补做）。
- **API 表** `app_api_t`（追加式，K10 总 440B）：显示/键/音/参数、ticks/rand32/asset_read、append_i32/af_capture(PA4)/handoff/serial/blit_page/lcd_feed/vfo_stage、mr/tx_power/gps_position、Si4732 直访等。
- **会话鉴权**：槽位管理命令（0x0730..0x0761）payload 须回带 0x0514 会话时间戳；**resume**：安全寄存器 1（0x1000）journal "RSJ1"，记录掉电前运行的 App 槽位（≥2s 一条），上电 `APP_ResumeOverlay` 校验后自动重启 App。
- **坑**：CRC 只保证完整性，App 是可信原生码无沙箱；擦槽可保留 tagged 配置。

---

## 13. 从零重写的最小驱动清单

| 模块 | 最小函数集 |
|---|---|
| 启动/电源 | `BOARD_Init`、`BOARD_K10_PowerPoll10ms/PowerOff`（PB7/STOP/复位进 BL） |
| NOR | Init、0xAB 唤醒、WaitWIP、Read(0x03)、WriteEnable+PageProgram、SectorErase、4KB RMW |
| BK4829 | 三线 Write/Read、Init 序列、GetRSSI、ToggleGpioOut、SetFrequency、RX_TurnOn、SetFilterBandwidth |
| 键盘 | Poll（列扫+防抖+extra 键映射）、PTT、PB7、信标键 |
| LCD | SPI blit 三函数 + 帧缓冲/状态行映射约定 |
| 背光/RGB | GPIO on/off + TX/RX 优先级状态机 |
| RTC | Init（LSE 探测）、双读 Utc、写保护 SetUtc、GPS 2s 同步 |
| GNSS | GPIO6 电源、USART1 9600/38400 切换、DMA 环轮询、RMC/GGA 解析、1.5s 新鲜度 |
| BLE | GPIO5 电源、USART3+DMA、CRC8408 封帧、0x0320/0321/0323 状态机、静默 30ms/间隔 70ms 限流 |
| Si4732 | Detect、PowerUp(mode,refclk)、Tune、Rsq、Io、LoadSsbPatch(NOR 0x0A0000)、PowerDown；与 BK1080 软件互斥 |
| USB/CDC | 描述符、D+ 重枚举、RX 环 + AB-CD 帧解析（K5/stock 双方言）、命令表 |
| 刷机 | **保留 `tools/k10_flash.py`**（协议实现见 §3.2）；新固件只需保持：Bootloader 不动、应用链接 0x08002000、向量表合法 |

**待验证清单**（设计新固件时先上机确认）：NOR 实际容量（JEDEC）与 0x200000 以后区域；K10 板是否实装 BK1080；Si4732 天线路径的物理切换细节；插座 K 口与 GNSS 的走线；发射功率/频误等射频指标。
