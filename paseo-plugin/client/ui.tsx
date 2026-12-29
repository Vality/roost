import type { PluginTheme } from "@getpaseo/plugin";
import { Icon, ScrollView as HostScrollView, TextInput as HostTextInput } from "@getpaseo/plugin/client/ui";
import { useMemo, type ReactNode } from "react";
import { Pressable, Text, View, type TextInputProps, type TextStyle } from "react-native";

export type RoostTheme = PluginTheme;
export type RoostColors = PluginTheme["colors"];

/**
 * The theme the PluginTheme exposes is the host theme's core palette; the host also has
 * `surface3` (the selected segment thumb / pressed surface) and hover tints. We derive
 * those from the core colors with the same relationship Paseo uses: in dark themes the
 * thumb is `surface3`, in light themes it is `surface0` over the `surface2` track.
 */
export type RoostPalette = RoostColors & {
  /** Selected-segment thumb, as Paseo's segmented control paints it. */
  thumb: string;
  /** Faint hairline for separators between feed rows. */
  hairline: string;
  /** Faint hover/pressed wash for rows and buttons on a surface. */
  wash: string;
};

/** #rrggbb -> rgba(); falls back to the input when the color is not a hex string. */
export function withAlpha(color: string, alpha: number): string {
  const m = /^#([0-9a-f]{6})$/i.exec(color.trim());
  if (!m) return color;
  const n = parseInt(m[1], 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

/** Relative luminance (WCAG) of a #rrggbb color. */
function luminance(color: string): number {
  const m = /^#([0-9a-f]{6})$/i.exec(color.trim());
  if (!m) return 0;
  const n = parseInt(m[1], 16);
  const f = (v: number) => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  };
  return 0.2126 * f((n >> 16) & 255) + 0.7152 * f((n >> 8) & 255) + 0.0722 * f(n & 255);
}

export function paletteOf(c: RoostColors): RoostPalette {
  // The host's dark themes use surface3 as the segment thumb; light themes use surface0
  // over the surface2 track. Detect the scheme from the surface luminance.
  const dark = luminance(c.surface0) < 0.5;
  return {
    ...c,
    thumb: dark ? withAlpha(c.foreground, 0.12) : c.surface0,
    hairline: withAlpha(c.foreground, dark ? 0.08 : 0.07),
    wash: withAlpha(c.foreground, dark ? 0.06 : 0.045),
  };
}

/** Paseo's type scale for plugin surfaces (from the host theme: content 15, base 14, sm 12). */
export const TYPE = {
  title: 16,
  content: 15,
  body: 14,
  small: 12,
  tiny: 11,
  /** The host's content line height: round(1.4 * 15). */
  contentLine: 21,
  bodyLine: 20,
} as const;

/** Paseo's spacing scale (host `spacing` map) for the values we use. */
export const SPACE = { 0.5: 2, 1: 4, 1.5: 6, 2: 8, 3: 12, 3.5: 14, 4: 16, 6: 24 } as const;

/** Paseo's border-radius scale: lg 8 (rows, cards, buttons, composer), xl 12 (popovers, modals), full for pills. */
export const RADIUS = { sm: 2, base: 4, md: 6, lg: 8, xl: 12, full: 9999 } as const;

/** Shared styles for every tab, derived from the Paseo theme and its control geometry. */
export function useRoostStyles(c: RoostColors) {
  return useMemo(() => {
    const p = paletteOf(c);
    return {
      p,
      root: { flex: 1, backgroundColor: c.surface0 },
      /** Mirrors the host list content: 16px gutter, roomy bottom inset. */
      body: { paddingHorizontal: SPACE[4], paddingTop: SPACE[3], paddingBottom: 48, gap: SPACE[3] },
      bodyGap: { gap: SPACE[3] },
      title: { color: c.foreground, fontSize: TYPE.title, fontWeight: "600" as const },
      sub: { color: c.foreground, fontSize: TYPE.body, fontWeight: "600" as const },
      text: { color: c.foreground, fontSize: TYPE.body, lineHeight: TYPE.bodyLine },
      textStrong: { color: c.foreground, fontSize: TYPE.body, lineHeight: TYPE.bodyLine, fontWeight: "600" as const },
      muted: { color: c.foregroundMuted, fontSize: TYPE.small, lineHeight: 17 },
      error: { color: c.statusDanger, fontSize: TYPE.small, lineHeight: 17 },
      ok: { color: c.statusSuccess, fontSize: TYPE.small, lineHeight: 17 },
      /** Cards: surface1 fill, hairline border, 8px radius, 12px padding (host card pattern). */
      card: {
        borderWidth: 1,
        borderColor: c.border,
        borderRadius: RADIUS.lg,
        padding: SPACE[3],
        gap: SPACE[2],
        backgroundColor: c.surface1,
      },
      row: { flexDirection: "row" as const, alignItems: "center" as const, flexWrap: "wrap" as const, gap: SPACE[2] },
      rowNoWrap: { flexDirection: "row" as const, alignItems: "center" as const, gap: SPACE[2] },
      msg: { gap: 2, paddingVertical: SPACE[1] },
      /** Feed row header: author in base-14 medium ink, time at sm-12 muted, on one line. */
      msgHeader: { flexDirection: "row" as const, alignItems: "baseline" as const, gap: SPACE[1.5], marginBottom: 2 },
      msgAuthor: { color: c.foreground, fontSize: TYPE.body, fontWeight: "500" as const },
      msgTime: { color: c.foregroundMuted, fontSize: TYPE.tiny, lineHeight: 15 },
      msgText: { color: c.foreground, fontSize: TYPE.content, lineHeight: TYPE.contentLine },
      msgThink: {
        borderLeftWidth: 2,
        borderLeftColor: c.border,
        paddingLeft: SPACE[2],
        marginVertical: SPACE[0.5],
      },
      separator: { height: 1, backgroundColor: p.hairline },
      /** The persistent hairline under pinned bars (host workspace-tab-strip border). */
      strip: {
        paddingHorizontal: SPACE[4],
        paddingTop: SPACE[3],
        paddingBottom: SPACE[2],
        borderBottomWidth: 1,
        borderBottomColor: c.border,
        backgroundColor: c.surface0,
        gap: SPACE[2],
      },
      /** Host FormTextInput md: white-surface-1 field, 6px radius, 8/3 paddings, 14pt text. */
      input: {
        minHeight: 36,
        paddingHorizontal: SPACE[3],
        paddingVertical: 6,
        borderWidth: 1,
        borderColor: c.border,
        borderRadius: RADIUS.md,
        backgroundColor: c.surface1,
        color: c.foreground,
        fontSize: TYPE.body,
        lineHeight: TYPE.bodyLine,
      },
      inputCompact: {
        minHeight: 30,
        paddingHorizontal: SPACE[2],
        paddingVertical: 4,
        borderWidth: 1,
        borderColor: c.border,
        borderRadius: RADIUS.md,
        backgroundColor: c.surface1,
        color: c.foreground,
        fontSize: TYPE.small,
        lineHeight: 17,
      },
      /** Button md: 36 min-height, full radius, 14pt text (host buttonMd). */
      btn: {
        minHeight: 36,
        paddingHorizontal: SPACE[3],
        borderRadius: RADIUS.full,
        alignItems: "center" as const,
        justifyContent: "center" as const,
        backgroundColor: c.surface2,
      },
      btnOutline: {
        minHeight: 36,
        paddingHorizontal: SPACE[3],
        borderRadius: RADIUS.full,
        alignItems: "center" as const,
        justifyContent: "center" as const,
        borderWidth: 1,
        borderColor: c.border,
      },
      btnPrimary: {
        minHeight: 36,
        paddingHorizontal: SPACE[3],
        borderRadius: RADIUS.full,
        alignItems: "center" as const,
        justifyContent: "center" as const,
        backgroundColor: c.accent,
      },
      btnSm: { minHeight: 28, paddingHorizontal: SPACE[2] },
      btnText: { color: c.foreground, fontSize: TYPE.body, fontWeight: "500" as const },
      btnSmText: { color: c.foreground, fontSize: TYPE.small, fontWeight: "500" as const },
      btnPrimaryText: { color: c.accentForeground, fontSize: TYPE.body, fontWeight: "600" as const },
      btnPrimarySmText: { color: c.accentForeground, fontSize: TYPE.small, fontWeight: "600" as const },
      disabled: { opacity: 0.5 },
      /** Segmented control (host track variant): surface2 track, full radius, 2px gap/padding. */
      seg: {
        flexDirection: "row" as const,
        alignItems: "center" as const,
        alignSelf: "flex-start" as const,
        backgroundColor: c.surface2,
        borderRadius: RADIUS.full,
        padding: 2,
        gap: 2,
      },
      segSegment: {
        minHeight: 28,
        paddingHorizontal: SPACE[3],
        borderRadius: RADIUS.full,
        flexDirection: "row" as const,
        alignItems: "center" as const,
        justifyContent: "center" as const,
        gap: SPACE[1],
        borderWidth: 1,
        borderColor: "transparent",
      },
      segLabel: { color: c.foregroundMuted, fontSize: TYPE.small, fontWeight: "normal" as const },
      segLabelActive: { color: c.foreground, fontSize: TYPE.small, fontWeight: "normal" as const },
      /** Composer: host composer shell — surface1, 1px border, 8px radius, soft shadow, 12px padding. */
      composer: {
        backgroundColor: c.surface1,
        borderWidth: 1,
        borderColor: c.border,
        borderRadius: RADIUS.lg,
        padding: SPACE[2],
        gap: SPACE[2],
        shadowColor: "#000",
        shadowOffset: { width: 0, height: 4 },
        shadowOpacity: 0.12,
        shadowRadius: 8,
        elevation: 2,
      },
      composerInput: {
        minHeight: 24,
        maxHeight: 120,
        paddingHorizontal: SPACE[1],
        paddingVertical: SPACE[1],
        color: c.foreground,
        fontSize: TYPE.content,
        lineHeight: TYPE.contentLine,
      },
      composerToolbar: { flexDirection: "row" as const, alignItems: "center" as const, justifyContent: "space-between" as const, gap: SPACE[2] },
      /** The pinned composer bar under the Room's scrolling feed: hairline top, surface0, 16px gutter. */
      composerDock: {
        paddingHorizontal: SPACE[4],
        paddingTop: SPACE[2],
        paddingBottom: SPACE[3],
        gap: SPACE[1],
        borderTopWidth: 1,
        borderTopColor: c.border,
        backgroundColor: c.surface0,
      },
      /** The Room's scrolling body: same gutter as `body`, a smaller bottom inset (the dock sits below). */
      roomBody: { paddingHorizontal: SPACE[4], paddingTop: SPACE[3], paddingBottom: SPACE[4], gap: SPACE[3] },
      /** A small section heading over a group of cards ("Done & cancelled · N"). */
      sectionLabel: { color: c.foregroundMuted, fontSize: TYPE.small, lineHeight: 17 },
      /** A horizontal control row that keeps its trailing button on the right. */
      summaryRow: {
        flexDirection: "row" as const,
        alignItems: "center" as const,
        flexWrap: "wrap" as const,
        gap: SPACE[2],
        minHeight: 28,
      },
      /** Settings-style row: label + control on one line, hint/error below (host SettingsRow pattern). */
      field: { gap: SPACE[1] },
      fieldLabel: { color: c.foreground, fontSize: TYPE.body, fontWeight: "500" as const },
      fieldHint: { color: c.foregroundMuted, fontSize: TYPE.small, lineHeight: 17 },
      fieldError: { color: c.statusDanger, fontSize: TYPE.small, lineHeight: 17 },
      chip: { paddingHorizontal: SPACE[2], paddingVertical: 2, borderRadius: RADIUS.full },
      chipText: { fontSize: TYPE.tiny, fontWeight: "600" as const },
      notice: {
        borderWidth: 1,
        borderColor: c.border,
        borderRadius: RADIUS.lg,
        paddingVertical: SPACE[2],
        paddingHorizontal: SPACE[3],
        gap: SPACE[1],
        backgroundColor: c.surface1,
      },
    };
  }, [c]);
}

export type RoostStyles = ReturnType<typeof useRoostStyles>;

/** Paseo-style button: primary (accent, pill), tonal (surface2 pill) or outline. Hover/press wash from the theme. */
export function Btn(props: {
  label: string;
  onPress: () => void;
  styles: RoostStyles;
  primary?: boolean;
  outline?: boolean;
  small?: boolean;
  disabled?: boolean;
  icon?: string;
  accessibilityLabel?: string;
}) {
  const { label, onPress, styles, primary, outline, small, disabled, icon, accessibilityLabel } = props;
  const c = styles.p;
  const base = primary ? styles.btnPrimary : outline ? styles.btnOutline : styles.btn;
  const text = primary ? (small ? styles.btnPrimarySmText : styles.btnPrimaryText) : small ? styles.btnSmText : styles.btnText;
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={accessibilityLabel ?? label}
      style={({ pressed, hovered }: { pressed: boolean; hovered?: boolean }) => [
        base,
        small ? styles.btnSm : null,
        !primary && (pressed || hovered) ? { backgroundColor: pressed ? c.surface2 : c.wash } : null,
        primary && (pressed || hovered) ? { backgroundColor: c.accent, opacity: pressed ? 0.85 : 0.92 } : null,
        disabled ? styles.disabled : null,
      ]}
      disabled={disabled}
      onPress={onPress}
    >
      {() => (
        <View style={styles.rowNoWrap}>
          {icon ? <Icon name={icon} size={small ? 13 : 15} color={primary ? c.accentForeground : c.foreground} /> : null}
          <Text style={text}>{label}</Text>
        </View>
      )}
    </Pressable>
  );
}

/**
 * A labelled field styled like the host's SettingsRow: label above, control, hint below and
 * an error in danger ink. The input itself is the host `TextInput` (focus/keyboard integration).
 */
export function Field(props: {
  value: string;
  onChangeText: (v: string) => void;
  placeholder?: string;
  colors: RoostColors;
  styles: RoostStyles;
  onSubmitEditing?: () => void;
  multiline?: boolean;
  flex?: boolean;
  label?: string;
  hint?: string;
  error?: string | null;
  compact?: boolean;
  keyboardType?: TextInputProps["keyboardType"];
  autoCapitalize?: TextInputProps["autoCapitalize"];
  editable?: boolean;
  onBlur?: () => void;
}) {
  const { value, onChangeText, placeholder, colors, styles, onSubmitEditing, multiline, flex, label, hint, error, compact, keyboardType, autoCapitalize, editable, onBlur } = props;
  const input = (
    <HostTextInput
      style={[
        compact ? styles.inputCompact : styles.input,
        flex ? { flex: 1, minWidth: 120 } : null,
        multiline ? { minHeight: 72, textAlignVertical: "top" as const } : null,
        error ? { borderColor: colors.statusDanger } : null,
        editable === false ? { opacity: 0.6 } : null,
      ]}
      value={value}
      onChangeText={onChangeText}
      onSubmitEditing={onSubmitEditing}
      onBlur={onBlur}
      placeholder={placeholder}
      placeholderTextColor={colors.foregroundMuted}
      keyboardType={keyboardType}
      autoCapitalize={autoCapitalize}
      editable={editable}
      multiline={multiline}
    />
  );
  if (!label && !hint && !error) return input;
  return (
    <View style={[styles.field, flex ? { flex: 1, minWidth: 120 } : null]}>
      {label ? <Text style={styles.fieldLabel}>{label}</Text> : null}
      {input}
      {error ? <Text style={styles.fieldError}>{error}</Text> : hint ? <Text style={styles.fieldHint}>{hint}</Text> : null}
    </View>
  );
}

export function ErrorLine({ error, styles }: { error: unknown; styles: RoostStyles }) {
  if (!error) return null;
  const msg = error instanceof Error ? error.message : String(error);
  return <Text style={styles.error}>{msg}</Text>;
}

export function Row({ styles, children }: { styles: RoostStyles; children: ReactNode }) {
  return <View style={styles.row}>{children}</View>;
}

/** Pick readable ink for a chip fill: whichever of the theme's two text inks contrasts more with it. */
function chipInk(color: string, styles: RoostStyles): string {
  const c = styles.p;
  const bg = luminance(color);
  const contrast = (fg: string) => {
    const a = luminance(fg), b = bg;
    return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
  };
  return contrast(c.foreground) >= contrast(c.surface0) ? c.foreground : c.surface0;
}

/** A status chip: tinted pill with readable ink (the host's badge idiom). */
export function Chip({ label, color, styles, ink }: { label: string; color: string; styles: RoostStyles; ink?: string }) {
  return (
    <View style={[styles.chip, { backgroundColor: color }]}>
      <Text style={[styles.chipText, { color: ink ?? chipInk(color, styles) }]} numberOfLines={1}>{label}</Text>
    </View>
  );
}

export type SegmentedOption<Value extends string> = { label: string; value: Value; icon?: string };

/**
 * Tabs as Paseo's native segmented control (the host `SegmentedControl`, "track" variant):
 * a surface2 pill track with a raised thumb on the selected segment. Horizontally scrollable
 * when the labels do not fit.
 */
export function Segmented<Value extends string>(props: {
  options: readonly SegmentedOption<Value>[];
  value: Value;
  onChange: (value: Value) => void;
  styles: RoostStyles;
  scrollable?: boolean;
  testID?: string;
}) {
  const { options, value, onChange, styles, scrollable, testID } = props;
  const c = styles.p;
  const track = (
    <View style={styles.seg} testID={testID} accessibilityRole="tablist">
      {options.map((o) => {
        const selected = o.value === value;
        return (
          <Pressable
            key={o.value}
            accessibilityRole="tab"
            accessibilityState={{ selected }}
            accessibilityLabel={o.label}
            onPress={() => { if (!selected) onChange(o.value); }}
            style={({ pressed, hovered }: { pressed: boolean; hovered?: boolean }) => [
              styles.segSegment,
              selected
                ? {
                    backgroundColor: c.thumb,
                    borderColor: c.border,
                    shadowColor: "#000",
                    shadowOffset: { width: 0, height: 1 },
                    shadowRadius: 2,
                    shadowOpacity: 0.18,
                    elevation: 1,
                  }
                : null,
              !selected && hovered ? { backgroundColor: c.wash } : null,
              !selected && pressed ? { backgroundColor: c.surface2 } : null,
            ]}
          >
            {() => (
              <>
                {o.icon ? <Icon name={o.icon} size={13} color={selected ? c.foreground : c.foregroundMuted} /> : null}
                <Text style={selected ? styles.segLabelActive : styles.segLabel} numberOfLines={1}>{o.label}</Text>
              </>
            )}
          </Pressable>
        );
      })}
    </View>
  );
  if (!scrollable) return track;
  return (
    <HostScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={{ paddingRight: SPACE[3] }}>
      {track}
    </HostScrollView>
  );
}

export const ROOST_TYPE = TYPE;
export type RoostTextStyle = TextStyle;
