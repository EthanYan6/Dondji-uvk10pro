# Dondji-uvk10pro

UV-K10 Pro（PY32F071 板）固件的从零设计工作区：平台文档 + 刷写工具。交互与驱动设计参考了社区固件的公开实现，硬件与校准以原厂机为基线。

## 仓库内容

```
docs/
  k10-capabilities.md   平台能力手册：内存地址分配、电源/DFU、串口协议、
                        GNSS/BLE/短波/RTC/NOR/射频/键盘/显示/App-ABI——调用方式与坑
  k10-framework.md      App 槽位地址分布、原厂资源地址、整体框架原理
tools/
  k10_flash.py          DFU 刷写器（协议见能力手册 §3.2）
```

## 刷机

```
python tools/k10_flash.py --list                     # 枚举手台 (USB 36B7:0001)
python tools/k10_flash.py --probe --port COM13       # 只读探测 Bootloader
python tools/k10_flash.py --port COM13 --image <固件>.bin
```

断线续写：`--x4 <hex> --start-page N`。刷写范围仅应用窗 0x08002000–0x0801FFFF；Bootloader 与校准区不动。

## 设计入口

1. `k10-capabilities.md` §13「从零重写的最小驱动清单」+ §1.1「内存地址分配」
2. `k10-framework.md` 三章：App 分布地址 / 原厂资源地址 / 整体框架原理
3. 待上机验证项见 `k10-capabilities.md` §4（NOR 容量、BK1080 实装、天线切换等）
