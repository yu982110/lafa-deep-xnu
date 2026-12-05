# ci/conf/lafa — lafa（realme GT8 Pro / SM8850）的初版驱动配置（覆盖层）

2026-11-13。上游 `oosexgang/hakios-xnu-kernel` 里**没有** lafa 的配置：
`devices/` 只有 `qemu`（+ `README.md`、`manifest.conf`），`configs/` 只有 8 个公共文件
（`common_defconfig`、`defconfig`、`open.config`、`persist.config`、`trace.config`、
`virt.config`、`boot-args.lst`、`symbols.tsv`）。本目录是给我们的 CI 用的**设备配置初版**，
结构照 SM8xxx 机型仓库的写法（参考 `oosexgang/hakios-sm7325`，POCO X5 Pro / SC7280；
以及 `wuxianlin/hackios-os_devices_oneplus-dodge`，OnePlus 13 / SM8750，同为 gen8 Snapdragon）。

## 用法（CI，尚未接入 workflow —— 由 Lead 决定）

本目录是 `devices/lafa/` 的**覆盖层**：只用其中 `configs/` 与 `soc/configs/` 两棵子树覆盖
设备包里同名文件，**不要** `cp -r ci/conf/lafa/. lafa/`（会把本 README 覆盖进设备包）。

在 `build-kernel-bare.yml` 的 `hakios source + lafa device package` 步骤里，
`cp -r lafa hakios/devices/lafa` 之后、`python3 tools/hakios-device.py check lafa` 之前插入：

```sh
cp -r ci/conf/lafa/configs/.     lafa/configs/
cp -r ci/conf/lafa/soc/configs/. lafa/soc/configs/
```

（我们的 `ci-repo/lafa/` 是设备包本体；等这些配置验证过，应当反向合并进
`ci-repo/lafa/configs/`，然后删掉本覆盖层。当前保留覆盖层是为了让「显示/触摸阶段」
有一个不碰设备包主干的实验位。）

## 当前阶段与取舍

- **显示**：`hakios` 的显示服务（`MiniIOSurface.cpp` / `MiniIOMobileFramebuffer.cpp`，
  或 `ci/patch-kernel-display.py` 装进去的 Sweet 实现）由 `xnu/hakios.patch` 与
  `iokit/conf/files.arm64` 无条件编进内核，**不经过** `CONFIG_HAKIOS_*`，所以本覆盖层
  对「出画面」不需要打开任何驱动。framebuffer 的地址映射由 `ci/patch-kernel-fb.py`
  与 `ci/patch-kernel-display.py` 负责，不在配置文件里。
- **触摸**：我们的机器是 **Synaptics S3910**（`lafa.dts:26079` `synaptics_tcm@0`，
  cmdline `touch_panel0=0:synaptics-s3910:boe`），上游 `drivers/input/conf` 的
  `GOODIX` 只覆盖 Goodix GT9916 / FocalTech FT3680，**两个都不匹配**。
  `CONFIG_HAKIOS_GOODIX` 保持关闭；等 `devices/lafa/drivers/input/hakios.synaptics.c`
  落地后再在此打开（见 `configs/lafa.config` 注释里的五步挂接法）。
- **GPU**：上游 `hakios.adreno.c` / `hakios.gpu.cpp` 是 **SC7280 的 Adreno 642L**，
  不是 SM8850 的 **Adreno 840**（gen8 / chipid `0x44050a01`）。所以本覆盖层明确
  `# CONFIG_HAKIOS_ADRENO is not set`；Adreno 840 的驱动是后续工作，参考
  `refs/data-a-live`（同 SoC 已跑通）与 dodge 的 `adreno8` 栈。
  **不要**为了「先编进去」而打开 `CONFIG_HAKIOS_ADRENO`：驱动里是 642L 的地址，
  真机上电顺序不对会让整机复位。

## 证据

- 上游目录树（api.github.com，`main` = `63fc2b4633`，2026-11-06）：
  `devices/qemu/`、`configs/` 8 个文件 —— 没有 lafa、没有 sm8850。
- 设备包本体：`ci-repo/lafa/`（CI 里 `cp -r lafa hakios/devices/lafa`）。
- 配置结构参考：`oosexgang/hakios-sm7325` 的 `configs/redwood.config` +
  `soc/configs/sc7280.config`；`wuxianlin/...dodge` 的 `configs/dodge.config`
  （含 `CONFIG_BOOTARGS` 整串）。
- 设备事实：`phone/lafa.dts`、`docs/touch-plan.md`、`docs/PLAN-display-gpu-input.md`。
