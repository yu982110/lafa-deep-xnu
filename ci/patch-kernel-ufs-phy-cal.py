#!/usr/bin/env python3
"""HAKIOS-LAFA-UFS-PHY-CAL: calibrate the QMP UFS PHY before the controller is enabled.

ABL does not only disable the UFS controller when it hands over to the booted kernel: it collapses
the UFS PHY's GDSC (GDSCR PWR_ON = 0, HCE = 0).  A QMP PHY that comes out of a power collapse has
no register state -- Linux programs it on every power up (drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:
qmp_ufs_power_on() + qmp_ufs_phy_calibrate(), called from ufs_qcom_power_up_sequence() before the
host controller's HCE is set).  ci/patch-kernel-ufs-coldstart.py brings the power domain and the
controller up and wakes the HIBERN8 link, but it leaves the PHY uncalibrated: on the reference the
controller then reports hcs=0x100f, yet the link runs on a PHY whose serdes/tx/rx/pcs registers
were never written.  This patch adds that missing step for the same SoC family.

It adds to hakios/drivers/storage/hakios.ufshc.c, after the cold start's own section and before
the whitelist:

  the register tables   the sm8750 QMP UFS PHY tables (SM8850 is the same PHY generation) from
                        Linux: sm8750_ufsphy_serdes[] (35), sm8750_ufsphy_tx[] (3),
                        sm8750_ufsphy_rx[] (50), sm8750_ufsphy_pcs[] (10),
                        sm8750_ufsphy_g4_pcs[] (2), sm8650_ufsphy_g5_pcs[] (4, reused by sm8750)
                        and sm8750_ufsphy_hs_b_pcs[] (1), each entry an offset in its PHY block
                        plus the value Linux writes there, with the Linux macro name in a comment.
  hc_ufs_gcc_power_on() Step 1, GCC: the PHY GDSCR out of its software collapse (SW_COLLAPSE 0,
                        RETAIN_FF_ENABLE 1) and the AXI/AHB clock branches on, then poll PWR_ON.
                        Repeated from the cold start because everything below needs it -- and
                        nothing of the PHY or the controller is read before PWR_ON reads back
                        (reading an unpowered peripheral can stall the bus).
  hc_ufs_phy_calibrate() Step 2, the QMP PHY: set SW_PWRDN in the PCS's POWER_DOWN_CONTROL, write
                        serdes, both lanes' tx and rx, pcs, the gear table (ufs_phy_gear=5 default,
                        else G4) and optionally the HS-B table (ufs_phy_hs_b=1), clear the PCS's
                        SW_RESET, set SERDES_START and poll PCS_READY_STATUS.PCS_READY (Linux's
                        order and timeout: 10 ms).  Every wait has a timeout.
  hc_ufs_hce_enable()   Step 3, the controller: HCE (0x34 bit 0) = 1, wait for HCE (writing it
                        again if the controller clears it while it initializes -- HCE 1 -> 0 -> 1),
                        then wait for HCS.UTRLRDY (bit 1) and HCS.UTMRLRDY (bit 2).
  hc_ufs_phy_power_on() the three steps in order; the controller's registers are mapped between
                        step 2 and step 3, so the first register read of the controller happens
                        after the PHY has been calibrated.
  hc_ufs_phy_coldstart() the boot-argument branch, called where ufshc_probe() used to call
                        hc_ufs_coldstart(false):
                          ufs_coldstart=0/unset  nothing happens -- not one register is touched,
                                                 the driver behaves exactly as before (default).
                          ufs_coldstart=1        the old cold start, unchanged: GCC power + HCE,
                                                 then DME_HIBERNATE_EXIT -- the control for
                                                 comparing the two power-on sequences.
                          ufs_coldstart=2        the full sequence: GCC power, QMP PHY calibration,
                                                 HCE + HCS ready, then DME_HIBERNATE_EXIT.
                          ufs_coldstart=3        the old wake-only: DME_HIBERNATE_EXIT on a
                                                 controller that is already up.

Every failure prints the step, the register value and the errno it returns (ETIMEDOUT from the
polling, ENOMEM when a window does not map); nothing panics and no poll can wait forever, so the
probe goes on with what the loader left.  The three extra knobs are read only when ufs_coldstart=2:
ufs_phy_gear=5 (default) or anything else for the G4 capability table; ufs_phy_hs_b=1 for rate B.

Expected lines in the kernel log (prefix "ufs: phy:"; also kept in the loader's ring at the end):

    ufs: phy: ufs_coldstart=2: GCC power, QMP PHY calibration, HCE, then the link wake
    ufs: phy: GDSCR 004d2200 before (PWR_ON 0, SW_COLLAPSE 1)
    ufs: phy: GDSCR 884d2200 written (SW_COLLAPSE 0, RETAIN_FF_ENABLE 1); AXI ... -> ...00000001, AHB ...
    ufs: phy: GDSCR 884d2201 after 172 us (PWR_ON 1): GCC has the PHY powered
    ufs: phy: PHY at 1d80000: POWER_DOWN_CONTROL ..., SW_RESET ..., PHY_START ..., PCS_READY_STATUS ... before
    ufs: phy: tables written: serdes 35, tx 3 x2, rx 50 x2, pcs 10, gear 0x..., hs_b 0
    ufs: phy: PCS_READY_STATUS 00000001 after ... us (PCS_READY 1): the QMP PHY is calibrated
    ufs: phy: HCE 00000000 -> 1 (0 1->0->1 rewrites), HCS 0000010f (UTRLRDY 1, UTMRLRDY 1) after ... us
    ufs: coldstart: DME_HIBERNATE_EXIT ...
    ufs: phy: full cold start done: the QMP PHY is calibrated, the controller is up and the UniPro link is awake

This patch is a companion of ci/patch-kernel-ufs-coldstart.py and has to run after it (its insertion
point is the end of that patch's section, and it reuses hc_gcc/hc_gcc_read/hc_gcc_write, the GDSCR
and GCC_UFS_PHY_* defines, hc_ufs_coldstart() and hc_ufs_hibern8_exit()).  Idempotent: a second run
prints that the mark is there and does nothing.  On a tree without the cold start's patch -- or with
a driver this patch does not know -- it prints MISS and exits 1, without writing.

    python3 ci/patch-kernel-ufs-coldstart.py hakios
    python3 ci/patch-kernel-ufs-phy-cal.py hakios

The device tree's ufsphy_mem@1d80000 (PHY base 0x1d80000, reg size 0x2000, blocks from
qmp_ufs_offsets_v6) is the address the lafa reference used; the HC is at 0x1d84000 and GCC's UFS PHY
window at 0x177000, both already defined by the cold start patch.

What this patch does NOT do, and what to try first if ufs_coldstart=2 ends in a PCS_READY timeout on
the phone (all three are in the DT's ufsphy node, but the SM8850's GCC offsets are not the sm8750
ones -- this SO's AHB branch is at 0x77024 while sm8750's is 0x77028, so they are not guessed here):

  - GCC_UFS_PHY_PHY_AUX_CLK ("ref_aux" in the DT; sm8750 branch enable at 0x770bc) and
    TCSR_UFS_CLKREF_EN ("qref", in the TCSR block) -- the SerDes PLL's reference clock;
  - the PHY reset the DT calls "ufsphy" (reset provider is ufs_mem_hc itself: Linux's
    ufs_qcom_reset_assert()/deassert_reset(), which the QMP driver pulses around the table writes);
  - the GCC_UFS_PHY_BCR block reset (sm8750: 0x77000).
"""
import pathlib
import sys

MARK = "HAKIOS-LAFA-UFS-PHY-CAL"

# ------------------------------------------------------------------------------------------------
# The C this patch adds.  It is inserted at the end of the cold start's section, before the
# whitelist: every helper it reuses (hc_gcc, hc_gcc_read(), hc_gcc_write(), GDSCR_*, GCC_UFS_PHY_*,
# CLK_BRANCH_EN, hc_ufs_coldstart(), hc_ufs_hibern8_exit()) is already in scope there.
PHY_C = r'''/* ---- HAKIOS-LAFA-UFS-PHY-CAL: calibrate the QMP PHY before the controller is enabled ---- */

/*
 * ABL does not only disable the controller: it collapses the PHY's power domain, and a QMP PHY
 * that comes out of a power collapse has no register state -- Linux programs it on every power up
 * (phy-qcom-qmp-ufs.c: qmp_ufs_power_on() + qmp_ufs_phy_calibrate(), from ufs_qcom_power_up_sequence()
 * before HCE).  The cold start above powers the domain and enables the controller, but leaves the
 * PHY uncalibrated.  This section adds the missing step, in Linux's order:
 *
 *   1. GCC: the PHY's GDSCR out of its software collapse and its AXI/AHB clock branches on,
 *      PWR_ON waited for.  Nothing of the PHY or the controller is read before PWR_ON reads back:
 *      reading an unpowered peripheral can stall the bus (soc-porting.md).
 *   2. the PHY: out of software power down, the sm8750 serdes/tx/rx/pcs tables (and the gear
 *      capability table), SW_RESET cleared, SerDes started, PCS_READY waited for.
 *   3. the controller: HCE set and waited for (written again if the controller clears it while it
 *      initializes -- HCE 1 -> 0 -> 1), then HCS.UTRLRDY/UTMRLRDY.
 *
 * Only the boot argument ufs_coldstart=2 (or 3, the old wake-only) reaches any of this.
 */

/* the PHY's base and the blocks inside it (Linux's qmp_ufs_offsets_v6) */
#define UFS_PHY_PHYS                    0x1d80000ULL    /* ufsphy_mem@1d80000 */
#define UFS_PHY_SIZE                    0x2000          /* the second lane's blocks end at 0x1d80 */
#define UFS_PHY_SERDES                  0x0000
#define UFS_PHY_PCS                     0x0400
#define UFS_PHY_TX1                     0x1000
#define UFS_PHY_TX2                     0x1800
#define UFS_PHY_RX1                     0x1200
#define UFS_PHY_RX2                     0x1a00
/* the PCS registers (Linux's ufsphy_v6_regs_layout: QPHY_V6_PCS_UFS_*) */
#define UFS_PHY_PCS_PHY_START           0x000
#define UFS_PHY_PCS_POWER_DOWN_CONTROL  0x004
#define UFS_PHY_PCS_SW_RESET            0x008
#define UFS_PHY_PCS_READY_STATUS        0x1a8
/* the bits (phy-qcom-qmp.h): QPHY_SW_RESET, QPHY_POWER_DOWN_CONTROL, QPHY_START_CONTROL, PCS_READY */
#define UFS_PHY_START_BIT               (1u << 0)       /* SERDES_START */
#define UFS_PHY_PWRDN_BIT               (1u << 0)       /* SW_PWRDN */
#define UFS_PHY_SW_RESET_BIT            (1u << 0)       /* SW_RESET */
#define UFS_PHY_READY_BIT               (1u << 0)       /* PCS_READY */
/* Linux's PHY_INIT_COMPLETE_TIMEOUT, and the two waits for the controller */
#define UFS_PHY_READY_TIMEOUT_US        10000ULL
#define UFS_PHY_HCE_TIMEOUT_US          100000ULL
#define UFS_PHY_HCS_TIMEOUT_US          100000ULL
/* HCS: the driver defines HCS_DP and HCS_UTRLRDY (bits 0, 1) but not the second list's ready bit */
#define HCS_UTMRLRDY                    (1u << 2)       /* the task management request list is ready */

/*
 * The sm8750 QMP UFS PHY tables, taken from Linux's drivers/phy/qualcomm/phy-qcom-qmp-ufs.c
 * (sm8750_ufsphy_*; sm8850 is the same PHY generation).  Each entry is a register offset in its
 * block plus the value Linux writes there.  The name after each line is the Linux macro it came
 * from, so the tables can be diffed against upstream.
 */
struct hc_phy_reg {
	uint16_t offset;
	uint8_t value;
};

static const struct hc_phy_reg hc_phy_serdes[] = {
	{ 0x0110, 0xd9 },			/* QSERDES_V6_COM_SYSCLK_EN_SEL */
	{ 0x0174, 0x16 },			/* QSERDES_V6_COM_CMN_CONFIG_1 */
	{ 0x003c, 0x11 },			/* QSERDES_V6_COM_HSCLK_SEL_1 */
	{ 0x009c, 0x00 },			/* QSERDES_V6_COM_HSCLK_HS_SWITCH_SEL_1 */
	{ 0x0120, 0x01 },			/* QSERDES_V6_COM_LOCK_CMP_EN */
	{ 0x0124, 0x60 },			/* QSERDES_V6_COM_LOCK_CMP_CFG */
	{ 0x00f4, 0x1f },			/* QSERDES_V6_COM_PLL_IVCO */
	{ 0x00f8, 0x1f },			/* QSERDES_V6_COM_PLL_IVCO_MODE1 */
	{ 0x00fc, 0x07 },			/* QSERDES_V6_COM_CMN_IETRIM */
	{ 0x0100, 0x20 },			/* QSERDES_V6_COM_CMN_IPTRIM */
	{ 0x0140, 0x04 },			/* QSERDES_V6_COM_VCO_TUNE_MAP */
	{ 0x013c, 0x40 },			/* QSERDES_V6_COM_VCO_TUNE_CTRL */
	{ 0x0268, 0x06 },			/* QSERDES_V6_COM_ADAPTIVE_ANALOG_CONFIG */
	{ 0x0088, 0x41 },			/* QSERDES_V6_COM_DEC_START_MODE0 */
	{ 0x0070, 0x06 },			/* QSERDES_V6_COM_CP_CTRL_MODE0 */
	{ 0x0074, 0x18 },			/* QSERDES_V6_COM_PLL_RCTRL_MODE0 */
	{ 0x0078, 0x14 },			/* QSERDES_V6_COM_PLL_CCTRL_MODE0 */
	{ 0x026c, 0x06 },			/* QSERDES_V6_COM_CP_CTRL_ADAPTIVE_MODE0 */
	{ 0x0270, 0x18 },			/* QSERDES_V6_COM_PLL_RCCTRL_ADAPTIVE_MODE0 */
	{ 0x0274, 0x14 },			/* QSERDES_V6_COM_PLL_CCTRL_ADAPTIVE_MODE0 */
	{ 0x0080, 0x7f },			/* QSERDES_V6_COM_LOCK_CMP1_MODE0 */
	{ 0x0084, 0x06 },			/* QSERDES_V6_COM_LOCK_CMP2_MODE0 */
	{ 0x0058, 0x92 },			/* QSERDES_V6_COM_BIN_VCOCAL_CMP_CODE1_MODE0 */
	{ 0x005c, 0x1e },			/* QSERDES_V6_COM_BIN_VCOCAL_CMP_CODE2_MODE0 */
	{ 0x0028, 0x4c },			/* QSERDES_V6_COM_DEC_START_MODE1 */
	{ 0x0010, 0x06 },			/* QSERDES_V6_COM_CP_CTRL_MODE1 */
	{ 0x0014, 0x18 },			/* QSERDES_V6_COM_PLL_RCTRL_MODE1 */
	{ 0x0018, 0x14 },			/* QSERDES_V6_COM_PLL_CCTRL_MODE1 */
	{ 0x0278, 0x06 },			/* QSERDES_V6_COM_CP_CTRL_ADAPTIVE_MODE1 */
	{ 0x027c, 0x18 },			/* QSERDES_V6_COM_PLL_RCCTRL_ADAPTIVE_MODE1 */
	{ 0x0280, 0x14 },			/* QSERDES_V6_COM_PLL_CCTRL_ADAPTIVE_MODE1 */
	{ 0x0020, 0x99 },			/* QSERDES_V6_COM_LOCK_CMP1_MODE1 */
	{ 0x0024, 0x07 },			/* QSERDES_V6_COM_LOCK_CMP2_MODE1 */
	{ 0x0050, 0xbe },			/* QSERDES_V6_COM_BIN_VCOCAL_CMP_CODE1_MODE1 */
	{ 0x0054, 0x23 },			/* QSERDES_V6_COM_BIN_VCOCAL_CMP_CODE2_MODE1 */
};

static const struct hc_phy_reg hc_phy_tx[] = {
	{ 0x007c, 0x00 },			/* QSERDES_UFS_V7_TX_LANE_MODE_1 */
	{ 0x0030, 0x07 },			/* QSERDES_UFS_V7_TX_RES_CODE_LANE_OFFSET_TX */
	{ 0x0034, 0x17 },			/* QSERDES_UFS_V7_TX_RES_CODE_LANE_OFFSET_RX */
};

static const struct hc_phy_reg hc_phy_rx[] = {
	{ 0x00d4, 0x0c },			/* QSERDES_UFS_V7_RX_UCDR_FO_GAIN_RATE2 */
	{ 0x00dc, 0x0c },			/* QSERDES_UFS_V7_RX_UCDR_FO_GAIN_RATE4 */
	{ 0x00f0, 0x04 },			/* QSERDES_UFS_V7_RX_UCDR_SO_GAIN_RATE4 */
	{ 0x01cc, 0x14 },			/* QSERDES_UFS_V7_RX_EQ_OFFSET_ADAPTOR_CNTRL1 */
	{ 0x00f4, 0x07 },			/* QSERDES_UFS_V7_RX_UCDR_PI_CONTROLS */
	{ 0x01d4, 0x0e },			/* QSERDES_UFS_V7_RX_OFFSET_ADAPTOR_CNTRL3 */
	{ 0x0054, 0x02 },			/* QSERDES_UFS_V7_RX_UCDR_FASTLOCK_COUNT_HIGH_RATE4 */
	{ 0x0010, 0x1c },			/* QSERDES_UFS_V7_RX_UCDR_FASTLOCK_FO_GAIN_RATE4 */
	{ 0x0024, 0x06 },			/* QSERDES_UFS_V7_RX_UCDR_FASTLOCK_SO_GAIN_RATE4 */
	{ 0x0178, 0x8e },			/* QSERDES_UFS_V7_RX_VGA_CAL_MAN_VAL */
	{ 0x01b4, 0x0f },			/* QSERDES_UFS_V7_RX_EQU_ADAPTOR_CNTRL4 */
	{ 0x0218, 0xce },			/* QSERDES_UFS_V7_RX_MODE_RATE_0_1_B0 */
	{ 0x021c, 0xce },			/* QSERDES_UFS_V7_RX_MODE_RATE_0_1_B1 */
	{ 0x0220, 0x18 },			/* QSERDES_UFS_V7_RX_MODE_RATE_0_1_B2 */
	{ 0x0224, 0x1a },			/* QSERDES_UFS_V7_RX_MODE_RATE_0_1_B3 */
	{ 0x0228, 0x0f },			/* QSERDES_UFS_V7_RX_MODE_RATE_0_1_B4 */
	{ 0x0230, 0x60 },			/* QSERDES_UFS_V7_RX_MODE_RATE_0_1_B6 */
	{ 0x0234, 0x62 },			/* QSERDES_UFS_V7_RX_MODE_RATE_0_1_B7 */
	{ 0x0248, 0x9a },			/* QSERDES_UFS_V7_RX_MODE_RATE2_B3 */
	{ 0x0254, 0xe2 },			/* QSERDES_UFS_V7_RX_MODE_RATE2_B6 */
	{ 0x0258, 0x06 },			/* QSERDES_UFS_V7_RX_MODE_RATE2_B7 */
	{ 0x0260, 0x1b },			/* QSERDES_UFS_V7_RX_MODE_RATE3_B0 */
	{ 0x0264, 0x1b },			/* QSERDES_UFS_V7_RX_MODE_RATE3_B1 */
	{ 0x0268, 0x98 },			/* QSERDES_UFS_V7_RX_MODE_RATE3_B2 */
	{ 0x026c, 0x9b },			/* QSERDES_UFS_V7_RX_MODE_RATE3_B3 */
	{ 0x0270, 0x2a },			/* QSERDES_UFS_V7_RX_MODE_RATE3_B4 */
	{ 0x0274, 0x12 },			/* QSERDES_UFS_V7_RX_MODE_RATE3_B5 */
	{ 0x027c, 0x06 },			/* QSERDES_UFS_V7_RX_MODE_RATE3_B7 */
	{ 0x0280, 0x01 },			/* QSERDES_UFS_V7_RX_MODE_RATE3_B8 */
	{ 0x0284, 0x93 },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SA_B0 */
	{ 0x0288, 0x93 },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SA_B1 */
	{ 0x028c, 0x60 },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SA_B2 */
	{ 0x0290, 0x99 },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SA_B3 */
	{ 0x0294, 0x5f },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SA_B4 */
	{ 0x0298, 0x92 },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SA_B5 */
	{ 0x029c, 0xe3 },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SA_B6 */
	{ 0x02a0, 0x06 },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SA_B7 */
	{ 0x02a8, 0x9b },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SB_B0 */
	{ 0x02ac, 0x9b },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SB_B1 */
	{ 0x02b0, 0x60 },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SB_B2 */
	{ 0x02b4, 0x99 },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SB_B3 */
	{ 0x02b8, 0x5f },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SB_B4 */
	{ 0x02bc, 0x92 },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SB_B5 */
	{ 0x02c0, 0xfb },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SB_B6 */
	{ 0x02c4, 0x06 },			/* QSERDES_UFS_V7_RX_MODE_RATE4_SB_B7 */
	{ 0x0028, 0x1f },			/* QSERDES_UFS_V7_RX_UCDR_SO_SATURATION */
	{ 0x0058, 0x94 },			/* QSERDES_UFS_V7_RX_UCDR_PI_CTRL1 */
	{ 0x00c4, 0xfa },			/* QSERDES_UFS_V7_RX_TERM_BW_CTRL0 */
	{ 0x0348, 0x30 },			/* QSERDES_UFS_V7_RX_DLL0_FTUNE_CTRL */
	{ 0x0380, 0x77 },			/* QSERDES_UFS_V7_RX_SIGDET_CAL_TRIM */
};

static const struct hc_phy_reg hc_phy_pcs[] = {
	{ 0x01fc, 0x02 },			/* QPHY_V6_PCS_UFS_MULTI_LANE_CTRL1 */
	{ 0x01f4, 0x43 },			/* QPHY_V6_PCS_UFS_TX_MID_TERM_CTRL1 */
	{ 0x0020, 0x40 },			/* QPHY_V6_PCS_UFS_PCS_CTRL1 */
	{ 0x002c, 0x33 },			/* QPHY_V6_PCS_UFS_PLL_CNTL */
	{ 0x0030, 0x0f },			/* QPHY_V6_PCS_UFS_TX_LARGE_AMP_DRV_LVL */
	{ 0x018c, 0x68 },			/* QPHY_V6_PCS_UFS_RX_SIGDET_CTRL2 */
	{ 0x0240, 0x0e },			/* QPHY_V6_PCS_UFS_TX_POST_EMP_LVL_S4 */
	{ 0x0244, 0x12 },			/* QPHY_V6_PCS_UFS_TX_POST_EMP_LVL_S5 */
	{ 0x0248, 0x15 },			/* QPHY_V6_PCS_UFS_TX_POST_EMP_LVL_S6 */
	{ 0x024c, 0x19 },			/* QPHY_V6_PCS_UFS_TX_POST_EMP_LVL_S7 */
};

static const struct hc_phy_reg hc_phy_g4_pcs[] = {
	{ 0x0074, 0x04 },			/* QPHY_V6_PCS_UFS_TX_HSGEAR_CAPABILITY */
	{ 0x00bc, 0x04 },			/* QPHY_V6_PCS_UFS_RX_HSGEAR_CAPABILITY */
};

static const struct hc_phy_reg hc_phy_g5_pcs[] = {
	{ 0x0074, 0x05 },			/* QPHY_V6_PCS_UFS_TX_HSGEAR_CAPABILITY */
	{ 0x00bc, 0x05 },			/* QPHY_V6_PCS_UFS_RX_HSGEAR_CAPABILITY */
	{ 0x012c, 0x4d },			/* QPHY_V6_PCS_UFS_RX_HS_G5_SYNC_LENGTH_CAPABILITY */
	{ 0x0220, 0x9e },			/* QPHY_V6_PCS_UFS_RX_HSG5_SYNC_WAIT_TIME */
};

static const struct hc_phy_reg hc_phy_hs_b_pcs[] = {
	{ 0x0020, 0x41 },			/* QPHY_V6_PCS_UFS_PCS_CTRL1 */
};

/* summary:
 * hc_phy_serdes    sm8750_ufsphy_serdes        35 entries, offsets 0x010..0x280
 * hc_phy_tx        sm8750_ufsphy_tx             3 entries, offsets 0x030..0x07c
 * hc_phy_rx        sm8750_ufsphy_rx            50 entries, offsets 0x010..0x380
 * hc_phy_pcs       sm8750_ufsphy_pcs           10 entries, offsets 0x020..0x24c
 * hc_phy_g4_pcs    sm8750_ufsphy_g4_pcs         2 entries, offsets 0x074..0x0bc
 * hc_phy_g5_pcs    sm8650_ufsphy_g5_pcs         4 entries, offsets 0x074..0x220
 * hc_phy_hs_b_pcs  sm8750_ufsphy_hs_b_pcs       1 entries, offsets 0x020..0x020
 */

/* the PHY's registers, mapped by hc_ufs_phy_calibrate() (0 until it runs) */
static vm_offset_t hc_phy;

static uint32_t
hc_phy_read(uint32_t offset)
{
	return *(volatile uint32_t *)(hc_phy + offset);
}

static void
hc_phy_write(uint32_t offset, uint32_t value)
{
	__asm__ volatile ("dsb sy" ::: "memory");
	*(volatile uint32_t *)(hc_phy + offset) = value;
	__asm__ volatile ("dsb sy" ::: "memory");
}

static void
hc_phy_write_table(uint32_t block, const struct hc_phy_reg *table, uint32_t count)
{
	uint32_t i;

	for (i = 0; i < count; i++) {
		hc_phy_write(block + table[i].offset, table[i].value);
	}
}

#define HC_PHY_COUNT(t)     ((uint32_t)(sizeof(t) / sizeof((t)[0])))
#define HC_PHY_TABLE(t)     (t), HC_PHY_COUNT(t)

/*
 * Wait until (hc_phy_read(offset) & mask) == value, or the timeout passes.  The last value read and
 * the time spent come back for the failure line; a caller that times out says so and fails.
 */
static bool
hc_phy_poll(uint32_t offset, uint32_t mask, uint32_t value, uint64_t timeout_us, uint32_t *last,
    uint64_t *elapsed_us)
{
	uint64_t started;

	started = mach_absolute_time();
	do {
		*last = hc_phy_read(offset);
		if ((*last & mask) == value) {
			*elapsed_us = hc_us_since(started);
			return true;
		}
		__builtin_arm_yield();
	} while (hc_us_since(started) < timeout_us);
	*elapsed_us = hc_us_since(started);
	return false;
}

/*
 * Step 1: GCC.  The PHY's GDSCR out of its software collapse (SW_COLLAPSE 0, RETAIN_FF_ENABLE 1),
 * then the AXI and AHB clock branches (EN 1, which clears CLK_OFF bit 31), then PWR_ON (bit 31) is
 * waited for.  This is the same sequence hc_ufs_poweron() runs for ufs_coldstart=1, repeated here so
 * that the full sequence does not depend on it -- and so that no PHY or controller register is read
 * before the power domain is up.
 */
static int
hc_ufs_gcc_power_on(void)
{
	uint32_t gdsc, axi, ahb;
	uint64_t started;

	if (hc_gcc == 0) {
		hc_gcc = ml_io_map((vm_offset_t)(GCC_PHYS + GCC_UFS_PHY_WINDOW), 0x1000);
	}
	if (hc_gcc == 0) {
		hc_say("ufs: phy: GCC does not map (errno %d = ENOMEM): the PHY is not powered on\n", ENOMEM);
		return ENOMEM;
	}
	gdsc = hc_gcc_read(GCC_UFS_PHY_GDSCR - GCC_UFS_PHY_WINDOW);
	hc_say("ufs: phy: GDSCR %08x before (PWR_ON %u, SW_COLLAPSE %u)\n", gdsc, (gdsc >> 31) & 1u, gdsc & 1u);
	gdsc &= ~GDSCR_SW_COLLAPSE;
	gdsc |= GDSCR_RETAIN_FF_ENABLE;
	hc_gcc_write(GCC_UFS_PHY_GDSCR - GCC_UFS_PHY_WINDOW, gdsc);
	axi = hc_gcc_read(GCC_UFS_PHY_AXI_ENABLE - GCC_UFS_PHY_WINDOW);
	ahb = hc_gcc_read(GCC_UFS_PHY_AHB_ENABLE - GCC_UFS_PHY_WINDOW);
	hc_gcc_write(GCC_UFS_PHY_AXI_ENABLE - GCC_UFS_PHY_WINDOW, CLK_BRANCH_EN);
	hc_gcc_write(GCC_UFS_PHY_AHB_ENABLE - GCC_UFS_PHY_WINDOW, CLK_BRANCH_EN);
	hc_say("ufs: phy: GDSCR %08x written (SW_COLLAPSE 0, RETAIN_FF_ENABLE 1); AXI %08x -> %08x, AHB %08x -> "
	    "%08x\n", gdsc, axi, hc_gcc_read(GCC_UFS_PHY_AXI_ENABLE - GCC_UFS_PHY_WINDOW), ahb,
	    hc_gcc_read(GCC_UFS_PHY_AHB_ENABLE - GCC_UFS_PHY_WINDOW));
	started = mach_absolute_time();
	do {
		gdsc = hc_gcc_read(GCC_UFS_PHY_GDSCR - GCC_UFS_PHY_WINDOW);
		__builtin_arm_yield();
	} while ((gdsc & GDSCR_PWR_ON) == 0 && hc_us_since(started) < 100000ULL);
	if ((gdsc & GDSCR_PWR_ON) == 0) {
		hc_say("ufs: phy: GDSCR %08x after %llu us: PWR_ON still 0 (errno %d = ETIMEDOUT), GCC did not power "
		    "the PHY\n", gdsc, hc_us_since(started), ETIMEDOUT);
		return ETIMEDOUT;
	}
	hc_say("ufs: phy: GDSCR %08x after %llu us (PWR_ON 1): GCC has the PHY powered\n", gdsc,
	    hc_us_since(started));
	return 0;
}

/*
 * Step 2: the QMP PHY's calibration, the order Linux's qmp_ufs_power_on() + qmp_ufs_phy_calibrate()
 * use.  Out of software power down (SW_PWRDN in the PCS's POWER_DOWN_CONTROL), the serdes table,
 * both lanes' tx and rx tables, the pcs table, the gear capability table, and optionally the HS-B
 * table; then the PCS's SW_RESET cleared, SERDES_START set, and PCS_READY_STATUS.PCS_READY waited
 * for with Linux's timeout.  ufs_phy_gear=5 (default) selects the G5 table, anything else the G4
 * one (which is also what Linux's overlay choice gives every lower gear); ufs_phy_hs_b=1 adds the
 * HS-B PCS setting for rate B.
 */
static int
hc_ufs_phy_calibrate(void)
{
	uint32_t gear = 5, hs_b = 0, reg, last = 0;
	uint64_t elapsed = 0;

	hc_phy = ml_io_map((vm_offset_t)UFS_PHY_PHYS, UFS_PHY_SIZE);
	if (hc_phy == 0) {
		hc_say("ufs: phy: the PHY's registers do not map (errno %d = ENOMEM): not calibrated\n", ENOMEM);
		return ENOMEM;
	}
	PE_parse_boot_argn("ufs_phy_gear", &gear, sizeof(gear));
	PE_parse_boot_argn("ufs_phy_hs_b", &hs_b, sizeof(hs_b));
	hc_say("ufs: phy: PHY at %llx: POWER_DOWN_CONTROL %08x, SW_RESET %08x, PHY_START %08x, PCS_READY_STATUS "
	    "%08x before\n", UFS_PHY_PHYS, hc_phy_read(UFS_PHY_PCS + UFS_PHY_PCS_POWER_DOWN_CONTROL),
	    hc_phy_read(UFS_PHY_PCS + UFS_PHY_PCS_SW_RESET), hc_phy_read(UFS_PHY_PCS + UFS_PHY_PCS_PHY_START),
	    hc_phy_read(UFS_PHY_PCS + UFS_PHY_PCS_READY_STATUS));
	/* out of software power down, as qmp_ufs_power_on() does */
	reg = hc_phy_read(UFS_PHY_PCS + UFS_PHY_PCS_POWER_DOWN_CONTROL);
	hc_phy_write(UFS_PHY_PCS + UFS_PHY_PCS_POWER_DOWN_CONTROL, reg | UFS_PHY_PWRDN_BIT);
	/* the register tables (qmp_ufs_init_all(): serdes, lanes, pcs) */
	hc_phy_write_table(UFS_PHY_SERDES, HC_PHY_TABLE(hc_phy_serdes));
	hc_phy_write_table(UFS_PHY_TX1, HC_PHY_TABLE(hc_phy_tx));
	hc_phy_write_table(UFS_PHY_TX2, HC_PHY_TABLE(hc_phy_tx));
	hc_phy_write_table(UFS_PHY_RX1, HC_PHY_TABLE(hc_phy_rx));
	hc_phy_write_table(UFS_PHY_RX2, HC_PHY_TABLE(hc_phy_rx));
	hc_phy_write_table(UFS_PHY_PCS, HC_PHY_TABLE(hc_phy_pcs));
	/* the gear overlay (qmp_ufs_get_gear_overlay()), then the HS-B PCS setting when rate B asks for it */
	if (gear == 5) {
		hc_phy_write_table(UFS_PHY_PCS, HC_PHY_TABLE(hc_phy_g5_pcs));
	} else {
		hc_phy_write_table(UFS_PHY_PCS, HC_PHY_TABLE(hc_phy_g4_pcs));
	}
	if (hs_b != 0) {
		hc_phy_write_table(UFS_PHY_PCS, HC_PHY_TABLE(hc_phy_hs_b_pcs));
	}
	hc_say("ufs: phy: tables written: serdes %u, tx %u x2, rx %u x2, pcs %u, gear %08x/%u, hs_b %u\n",
	    HC_PHY_COUNT(hc_phy_serdes), HC_PHY_COUNT(hc_phy_tx), HC_PHY_COUNT(hc_phy_rx),
	    HC_PHY_COUNT(hc_phy_pcs), gear, gear == 5 ? 5u : 4u, hs_b != 0 ? 1u : 0u);
	/* pull the PHY out of its own software reset, then start the SerDes (both are bit 0) */
	reg = hc_phy_read(UFS_PHY_PCS + UFS_PHY_PCS_SW_RESET);
	hc_phy_write(UFS_PHY_PCS + UFS_PHY_PCS_SW_RESET, reg & ~UFS_PHY_SW_RESET_BIT);
	reg = hc_phy_read(UFS_PHY_PCS + UFS_PHY_PCS_PHY_START);
	hc_phy_write(UFS_PHY_PCS + UFS_PHY_PCS_PHY_START, reg | UFS_PHY_START_BIT);
	hc_phy_poll(UFS_PHY_PCS + UFS_PHY_PCS_READY_STATUS, UFS_PHY_READY_BIT, UFS_PHY_READY_BIT,
	    UFS_PHY_READY_TIMEOUT_US, &last, &elapsed);
	if ((last & UFS_PHY_READY_BIT) == 0) {
		hc_say("ufs: phy: PCS_READY_STATUS %08x after %llu us: PCS_READY still 0 (errno %d = ETIMEDOUT), the "
		    "PHY did not calibrate\n", last, elapsed, ETIMEDOUT);
		return ETIMEDOUT;
	}
	hc_say("ufs: phy: PCS_READY_STATUS %08x after %llu us (PCS_READY 1): the QMP PHY is calibrated\n", last,
	    elapsed);
	return 0;
}

/*
 * Step 3: the controller.  HCE (0x34 bit 0) = 1 and wait for it; the controller may clear HCE for a
 * moment while it initializes its own state (HCE 1 -> 0 -> 1), so write it again when it does; then
 * wait for HCS to say the transfer lists are ready (UTRLRDY bit 1, UTMRLRDY bit 2).  Linux's
 * ufshcd_hba_enable() + execute_hce() do the same; both waits have a timeout.
 */
static int
hc_ufs_hce_enable(void)
{
	uint32_t hce_before, hce, hcs = 0, rewrites = 0;
	uint64_t started;
	bool on = false;

	hce_before = hc_read(UFSHC_HCE);
	hc_write(UFSHC_HCE, 1);
	started = mach_absolute_time();
	do {
		hce = hc_read(UFSHC_HCE);
		if ((hce & 1) != 0) {
			on = true;
			break;
		}
		__builtin_arm_yield();
	} while (hc_us_since(started) < UFS_PHY_HCE_TIMEOUT_US);
	if (!on) {
		hc_say("ufs: phy: HCE %08x after %llu us: HCE still 0 (errno %d = ETIMEDOUT), the controller did not "
		    "enable\n", hce, hc_us_since(started), ETIMEDOUT);
		return ETIMEDOUT;
	}
	started = mach_absolute_time();
	for (;;) {
		if (hc_us_since(started) >= UFS_PHY_HCS_TIMEOUT_US) {
			hc_say("ufs: phy: HCS %08x after %llu us: UTRLRDY/UTMRLRDY not both 1 (errno %d = ETIMEDOUT), "
			    "the controller did not initialize\n", hcs, hc_us_since(started), ETIMEDOUT);
			return ETIMEDOUT;
		}
		hce = hc_read(UFSHC_HCE);
		if ((hce & 1) == 0) {
			rewrites++;
			hc_say("ufs: phy: the controller cleared HCE to %08x while initializing; enabled again\n", hce);
			hc_write(UFSHC_HCE, 1);
			continue;
		}
		hcs = hc_read(UFSHC_HCS);
		if ((hcs & (HCS_UTRLRDY | HCS_UTMRLRDY)) == (HCS_UTRLRDY | HCS_UTMRLRDY)) {
			break;
		}
		__builtin_arm_yield();
	}
	hc_say("ufs: phy: HCE %08x -> 1 (%u 1->0->1 rewrites), HCS %08x (UTRLRDY 1, UTMRLRDY 1) after %llu us\n",
	    hce_before, rewrites, hcs, hc_us_since(started));
	return 0;
}

/*
 * The full power-on: GCC, the QMP PHY, then HCE -- in this order, because the controller must not be
 * enabled before the PHY runs.  The controller's registers are mapped only after the PHY is
 * calibrated (the map is not itself an access; the first read of the block is HCE, below).
 */
static int
hc_ufs_phy_power_on(void)
{
	int err;

	err = hc_ufs_gcc_power_on();
	if (err != 0) {
		return err;
	}
	err = hc_ufs_phy_calibrate();
	if (err != 0) {
		return err;
	}
	if (hc == 0) {
		hc = ml_io_map(UFSHC_PHYS, UFSHC_SIZE);
	}
	if (hc == 0) {
		hc_say("ufs: phy: the controller's registers do not map (errno %d = ENOMEM): not enabled\n", ENOMEM);
		return ENOMEM;
	}
	return hc_ufs_hce_enable();
}

/*
 * The boot argument, with the calibration added: 0/unset -- nothing at all; 1 -- the old cold start,
 * unchanged (the control); 2 -- the full sequence: GCC + QMP PHY calibration + HCE, then the link
 * wake; 3 -- the old wake-only (a controller that is already up).  Called once, at the top of
 * ufshc_probe(), before its first controller read; with the argument unset (or 0) it returns without
 * touching one register.
 */
static bool
hc_ufs_phy_coldstart(void)
{
	uint32_t mode = 0;
	int err;

	if (!PE_parse_boot_argn("ufs_coldstart", &mode, sizeof(mode))) {
		return false;                   /* off: not one register is touched */
	}
	if (mode != 2) {
		return hc_ufs_coldstart(mode == 3);     /* 0/unset and 1 unchanged; 3 the old wake-only */
	}
	hc_say("ufs: phy: ufs_coldstart=2: GCC power, QMP PHY calibration, HCE, then the link wake\n");
	err = hc_ufs_phy_power_on();
	if (err != 0) {
		hc_say("ufs: phy: the full power-on failed with errno %d; the probe goes on with what it has\n", err);
		return false;
	}
	if (!hc_ufs_hibern8_exit()) {
		hc_say("ufs: phy: the controller is up and calibrated but the UniPro link was NOT woken\n");
		return false;
	}
	hc_say("ufs: phy: full cold start done: the QMP PHY is calibrated, the controller is up and the UniPro "
	    "link is awake\n");
	return true;
}

'''

# The file's opening comment: the cold start patch says the controller is powered over GCC and the
# link woken; the full sequence also calibrates the PHY first.
HEADER_OLD = ''' * One exception, and only when the boot argument ufs_coldstart= asks for it
 * (HAKIOS-LAFA-UFS-COLDSTART): before the probe reads its first register, the controller is
 * powered on over GCC and the UniPro link is woken with one UIC DME_HIBERNATE_EXIT, because a
 * phone that starts without a computer is handed over with UFS powered down.
'''
HEADER_NEW = HEADER_OLD + ''' *
 * ufs_coldstart=2 additionally runs the QMP PHY's own calibration first (HAKIOS-LAFA-UFS-PHY-CAL):
 * a PHY whose power domain was collapsed has no register state to run the link with, so the serdes,
 * tx, rx and pcs tables are written and PCS_READY waited for before HCE is set.
'''

# The mode comment of hc_ufs_coldstart(): mode 2 no longer means wake-only on the probe's path --
# hc_ufs_phy_coldstart() takes it and runs the full sequence; mode 3 keeps the old wake-only.
MODE_OLD = ''' * The boot argument's values (the top of this file has them): unset or 0 -- nothing at all;
 * 1 -- power the controller, then wake the link; 2 -- only wake the link.  Called from
 * ufshc_probe() before its first register read, with wake_only = false.  A later caller that only
'''
MODE_NEW = ''' * The boot argument's values: unset or 0 -- nothing at all; 1 -- power the controller, then wake
 * the link; 2 -- not reached from the probe any more: hc_ufs_phy_coldstart() handles it with the
 * QMP PHY's calibration added (HAKIOS-LAFA-UFS-PHY-CAL); 3 -- only wake the link.  Called from
 * ufshc_probe() before its first register read, with wake_only = false.  A later caller that only
'''

# The probe: its comment still says hc_ufs_coldstart(), and the call becomes the new entry.
PROBE_COMMENT_OLD = ('\t * boot argument unset (or 0) hc_ufs_coldstart() returns without touching anything.\n')
PROBE_COMMENT_NEW = (
    '\t * boot argument unset (or 0) hc_ufs_phy_coldstart() returns without touching anything; 2 runs\n'
    '\t * the full sequence, the QMP PHY calibration included (HAKIOS-LAFA-UFS-PHY-CAL).\n'
)
CALL_OLD = '\t(void)hc_ufs_coldstart(false);\n'
CALL_NEW = '\t(void)hc_ufs_phy_coldstart();\n'

# The insertion point: the end of the cold start's section, right before the whitelist marker.
FUNCS_OLD = '/* ---- the whitelist: the one check every command passes before it goes into a slot ---- */\n'
FUNCS_NEW = PHY_C + FUNCS_OLD

REPLACEMENTS = [
    ("the file's opening comment", HEADER_OLD, HEADER_NEW),
    ("the cold start's mode comment", MODE_OLD, MODE_NEW),
    ("the probe's cold-start comment", PROBE_COMMENT_OLD, PROBE_COMMENT_NEW),
    ("the probe's call of hc_ufs_coldstart()", CALL_OLD, CALL_NEW),
    ("the end of the cold start's section", FUNCS_OLD, FUNCS_NEW),
]


def find_driver(argument: str):
    """The driver the kernel is built from, found from the hakios checkout (or an xnu tree in it)."""
    root = pathlib.Path(argument)
    candidates = [
        # the argument is the cloned hakios repository, as this workflow passes it ("hakios")
        root / "drivers/storage/hakios.ufshc.c",
        # the argument is the kernel tree inside that repository (hakios/xnu-src/xnu-...)
        root.parent.parent / "drivers/storage/hakios.ufshc.c",
        root.parent.parent.parent / "drivers/storage/hakios.ufshc.c",
        root.parent / "drivers/storage/hakios.ufshc.c",
        # a kernel tree that already has the driver synced into it
        root / "bsd/dev/hakios.ufshc.c",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return next((p for p in root.rglob("hakios.ufshc.c")), None)


def patch_driver(path: pathlib.Path) -> int:
    text = path.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK in text:
        print("patch-ufs-phy-cal: %s already has %s" % (path, MARK))
        return 0
    if "HAKIOS-LAFA-UFS-COLDSTART" not in text:
        print("patch-ufs-phy-cal: MISS the cold start's section in %s: this patch runs after "
              "ci/patch-kernel-ufs-coldstart.py" % path)
        return 1
    for what, old, new in REPLACEMENTS:
        found = text.count(old)
        if found != 1:
            print("patch-ufs-phy-cal: MISS %s in %s (%d match(es) of the text this patch knows)"
                  % (what, path, found))
            return 1
        text = text.replace(old, new, 1)
    if MARK not in text:
        print("patch-ufs-phy-cal: MISS the patch did not write its mark into %s" % path)
        return 1
    path.write_text(text, encoding="utf-8", errors="surrogateescape")
    print("patch-ufs-phy-cal: patched %s" % path)
    print("patch-ufs-phy-cal: %s added: ufs_coldstart=2 powers GCC, calibrates the QMP PHY (sm8750 "
          "tables), enables HCE and wakes the link; 1 is the old sequence; 0/unset: unchanged" % MARK)
    return 0


def main() -> int:
    root = sys.argv[1] if len(sys.argv) > 1 else "xnu"
    driver = find_driver(root)
    if driver is None:
        print("patch-ufs-phy-cal: MISS hakios/drivers/storage/hakios.ufshc.c (searched from %s)" % root)
        return 1
    return patch_driver(driver)


if __name__ == "__main__":
    sys.exit(main())
