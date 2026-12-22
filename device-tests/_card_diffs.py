"""Known differences between cards, for tools/compare_cards.py. Not a test file (the leading
underscore keeps the runner from loading it).

KNOWN is a list of rules. A difference that a rule covers is reported as known, under the rule's
name; everything else is new. The first rule that covers a difference takes it. A rule has:

  name     what the report calls it
  why      one line: the reason, or where it's written up
  chips    the two PCI device IDs it's about; it then only applies between those two chips. Leave it
           out for values that vary from run to run on any card (timing, power-up contents)
  test, case, what, field
           regular expressions (whole match; default: anything). what is t.result()'s name for the
           value; field is where in the value: ".GUI_STAT", "[0][1]", "" for the value itself, a
           name without a dot for one of t.result()'s extra fields, "(bytes)" for the contents of
           a t.save() file

and at most one condition on the two values; without one the rule covers any difference there:

  mask     integers that differ only in these bits
  values   {device ID: the integer that chip gives}
  near     (fraction, amount): numbers within that fraction of the larger one, or that far apart
  when     a function (a, b), each a Side with value (at this field), device and at(what), which
           returns the value of the same field in another result of the same case

Keep rules narrow: one that covers too much hides what the comparison is for. A drawn surface can
only be covered whole, so pin those to the exact cases. Rules with chips whose cases ran on both
cards without the difference showing up are listed too, as they may be out of date.

OTHER_TOOLS names tests that need a comparison of their own: {test regular expression: command}.
"""

RAGE2DVD, RAGE2C_PCI = 0x4755, 0x4756
RAGE2_PAIR = (RAGE2DVD, RAGE2C_PCI)

# Registers that ignore writes with SCALE_3D_FCN 0 keep whatever the last draw left in them
_LEFTOVER = (r"\.(DST_BRES_LNTH|SCALE_(PITCH|VACC|HACC|Y_PITCH)|(RED|GREEN|BLUE|ALPHA|Z|S|T)_START|"
             r"[ST]_XINC_START|[ST]_Y_INC)")


def _untouched(a, b):
    """On both cards the register still reads what it did before the case wrote anything."""
    def same(side, fcn):
        return side.value == side.at(f"{fcn} after zeroed")
    return any(same(a, fcn) and same(b, fcn) for fcn in ("fcn0", "fcn3"))


KNOWN = [
    # ---------------------------------------------------------------- any two runs
    dict(name="time to idle", why="timed in steps of 10 ms; the RAGE IIC PCI's trapezoids are about 10% faster",
         test="rage2_stall_.*", what="idle", field=r"\.(wall_s|within_6s_ms|after_6s_s)", near=(0.25, 20)),
    dict(name="time to idle", why="timed in steps of 10 ms; the RAGE IIC PCI's trapezoids are about 10% faster",
         test="rage2_stall_.*", what="GUI_STAT series .*", field=r"\[\d+\]\[0\]", near=(0.25, 20)),
    dict(name="GUI_STAT while drawing", why="read right after the start: busy and scissor flags depend on the moment",
         what="GUI_STAT after the start", mask=0x03FF0F01),
    dict(name="power-up palette", why="the DAC's palette and pixel mask aren't set by the bring-up",
         what="DAC before", field=r"\.(DAC_MASK|palette|entries_).*"),
    dict(name="registers left from the last draw", why="unchanged by the case on both cards",
         test="rage2_3d_readback", what="fcn[03] after .*", field=_LEFTOVER, when=_untouched),
    dict(name="registers left from the last draw", why="the scaler doesn't use these two and the cases don't write them",
         test="rage2_scaler_.*", what="after", field=r"\[\d+\]\.(GREEN|BLUE)_START"),
    dict(name="CL8 without DAC_CNTL bit 11", why="without DAC_CNTL bit 11 every texel is one arbitrary palette entry, and it changes between boots",
         test="rage2_tex_(palette|dac|cl8)", field=r"\(bytes\)"),
    dict(name="CL8 without DAC_CNTL bit 11", why="without DAC_CNTL bit 11 every texel is one arbitrary palette entry, and it changes between boots",
         test="rage2_odds_scaler", case="cl8_no_bit11", field=r"\(bytes\)"),
    dict(name="TEX_PALETTE without DAC_CNTL bit 11", why="with bit 10 alone the 256 writes change entry 0 only, to one of the last colours written",
         test="rage2_odds_palette", case="[45]00", field=r"\.(same_bits|eight_bit)\[\d+\]"),
    dict(name="palette ports with DAC_CNTL bits 10 and 11", why="with both bits set every read gives the same arbitrary colour",
         test="rage2_odds_palette", case="[CD]00", field=r"\.same_bits\[\d+\]"),
    dict(name="CL8 without DAC_CNTL bit 11", why="without DAC_CNTL bit 11 every texel is one arbitrary palette entry, and it changes between boots",
         test="rage2_tex_macpal", case="dac_draw_100|tex_.*_draw_plain", field=r"\(bytes\)"),
    dict(name="CL8 without DAC_CNTL bit 11", why="without DAC_CNTL bit 11 every texel is one arbitrary palette entry, and it changes between boots",
         test="rage2_cl8_fixed", case="(?!.*(bit11|bit10|mask_00)).*", field=r"\(bytes\)|\.(commonest|distinct).*"),
    dict(name="draw cut off by the 200 ms wait", why="stopped by an engine reset part-way; how far it got is timing",
         test="rage2_stall_phase", case="p383|all", what="registers after", field=r"\.(DST_X|DST_Y|DST_BRES_LNTH|(DST|TRAIL)_BRES_ERR|GUI_STAT)|stuck"),
    dict(name="draw cut off by the 200 ms wait", why="stopped by an engine reset part-way; how far it got is timing",
         test="rage2_stall_phase", case="all", what="drawn|file rows.zlib|stuck"),

    # ---------------------------------------------------------------- RAGE II+DVD / RAGE IIC PCI
    dict(name="GUI_STAT bits 25:16", why="0x30 idle on the II+DVD, 0x80 on the IIC PCI (free FIFO entries?)",
         chips=RAGE2_PAIR, field=r"(\[\d+\])?\.GUI_STAT", mask=0x03FF0000),
    dict(name="GUI_STAT bits 25:16", why="0x30 idle on the II+DVD, 0x80 on the IIC PCI (free FIFO entries?)",
         chips=RAGE2_PAIR, what="(?i)gui_stat.*", field=r"\[\d+\]\[1\]|", mask=0x03FF0000),
    dict(name="GUI_STAT bits 25:16", why="0x30 idle on the II+DVD, 0x80 on the IIC PCI (free FIFO entries?)",
         chips=RAGE2_PAIR, test="rage2_gui_stat_flags", field="", mask=0x03FF0000),
    dict(name="GUI_STAT bits 25:16", why="0x30 idle on the II+DVD, 0x80 on the IIC PCI (free FIFO entries?)",
         chips=RAGE2_PAIR, test="rage2_scissor_compare", what="gui_stat", mask=0x03FF0000),
    dict(name="GUI_STAT bits 25:16", why="0x30 idle on the II+DVD, 0x80 on the IIC PCI (free FIFO entries?)",
         chips=RAGE2_PAIR, test="rage2_gui_stat_flags", field=r"bytes\[2\]|words\[1\]",
         values={RAGE2DVD: 0x30, RAGE2C_PCI: 0x80}),
    dict(name="DAC_CNTL bit 14", why="set after the bring-up on the IIC PCI only",
         chips=RAGE2_PAIR, field=r"\.DAC_CNTL|dac_cntl_during_load", mask=0x4000),
    dict(name="DAC_CNTL bit 14", why="set after the bring-up on the IIC PCI only",
         chips=RAGE2_PAIR, test="rage2_odds_palette", field="dac_cntl", mask=0x4000),
    dict(name="CONFIG_STAT0 straps", why="SGRAM (type 5) on the II+DVD, SDRAM (type 4) on the IIC PCI",
         chips=RAGE2_PAIR, field=r"\.CONFIG_STAT0", values={RAGE2DVD: 0x15, RAGE2C_PCI: 0x00800094}),
    dict(name="blend source codes 6/7", why="bitwise on the II+DVD, the same as 4/5 on the IIC PCI",
         chips=RAGE2_PAIR, test="rage2_blend_codes|rage2_blend67_.*|rage2_blend16_factor", case="(.*_)?s[67]_.*", field=r"\(bytes\)"),
    dict(name="blend source codes 6/7", why="bitwise on the II+DVD, the same as 4/5 on the IIC PCI",
         chips=RAGE2_PAIR, test="rage2_alpha_dst", case=".*_dstalpha", field=r"\(bytes\)"),
    dict(name="HW_DEBUG bit 18", why="which wrong value reads back varies from run to run",
         chips=(RAGE2C_PCI, RAGE2C_PCI), test="rage2_vram", case="stream", what="host", field=r"first.*"),
    dict(name="HW_DEBUG bit 18", why="the IIC PCI's SDRAM needs it set; without it the high half of every 64-bit word is wrong",
         chips=RAGE2_PAIR, test="rage2_vram", case="stream", what="host|clear .*|fill32|fill16"),
    dict(name="HW_DEBUG bit 18", why="the IIC PCI's SDRAM needs it set; without it the high half of every 64-bit word is wrong",
         chips=RAGE2_PAIR, test="rage2_vram", what="HW_DEBUG.*", values={RAGE2DVD: 0x40, RAGE2C_PCI: 0x60000}),
    dict(name="GUI_STAT bits 25:16", why="0x30 idle on the II+DVD, 0x80 on the IIC PCI (free FIFO entries?)",
         chips=RAGE2_PAIR, test="rage2_stall_.*", field="(stuck)?", mask=0x03FF0000),
]

OTHER_TOOLS = {
    "macrun_.*": "tools/rage2_macrun_compare.py",
}
