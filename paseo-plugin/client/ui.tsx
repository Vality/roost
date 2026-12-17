import type { PluginTheme } from "@getpaseo/plugin";
import { useMemo } from "react";
import { Pressable, Text, TextInput, View } from "react-native";

export type RoostTheme = PluginTheme;
export type RoostColors = PluginTheme["colors"];

/** Shared styles for every tab, derived from the Paseo theme. */
export function useRoostStyles(c: RoostColors) {
  return useMemo(() => ({
    root: { flex: 1, backgroundColor: c.surface0 },
    body: { padding: 14, gap: 10 },
    title: { color: c.foreground, fontSize: 16, fontWeight: "600" as const },
    sub: { color: c.foreground, fontSize: 14, fontWeight: "600" as const },
    text: { color: c.foreground },
    muted: { color: c.foregroundMuted, fontSize: 12 },
    error: { color: c.statusDanger, fontSize: 12 },
    ok: { color: c.statusSuccess, fontSize: 12 },
    card: { borderWidth: 1, borderColor: c.border, borderRadius: 8, padding: 8, marginBottom: 6 },
    row: { flexDirection: "row" as const, alignItems: "center" as const, flexWrap: "wrap" as const, gap: 6 },
    msg: { paddingVertical: 3 },
    input: { borderWidth: 1, borderColor: c.border, borderRadius: 6, padding: 8, color: c.foreground, backgroundColor: c.surface1 },
    btn: { paddingHorizontal: 10, paddingVertical: 6, borderRadius: 6, borderWidth: 1, borderColor: c.border },
    btnPrimary: { paddingHorizontal: 10, paddingVertical: 6, borderRadius: 6, backgroundColor: c.accent },
    btnText: { color: c.foreground },
    btnPrimaryText: { color: c.accentForeground },
    tab: { paddingHorizontal: 10, paddingVertical: 5, borderRadius: 6, borderWidth: 1, borderColor: c.border },
    tabActive: { paddingHorizontal: 10, paddingVertical: 5, borderRadius: 6, backgroundColor: c.accent, borderWidth: 1, borderColor: c.accent },
  }), [c]);
}

export type RoostStyles = ReturnType<typeof useRoostStyles>;

export function pill(color: string): any {
  return { paddingHorizontal: 6, paddingVertical: 1, borderRadius: 999, backgroundColor: color, marginLeft: 6 };
}

export function Btn(props: {
  label: string;
  onPress: () => void;
  styles: RoostStyles;
  primary?: boolean;
  disabled?: boolean;
}) {
  const { label, onPress, styles, primary, disabled } = props;
  return (
    <Pressable
      style={[primary ? styles.btnPrimary : styles.btn, disabled ? { opacity: 0.5 } : null]}
      disabled={disabled}
      onPress={onPress}
    >
      <Text style={primary ? styles.btnPrimaryText : styles.btnText}>{label}</Text>
    </Pressable>
  );
}

export function Field(props: {
  value: string;
  onChangeText: (v: string) => void;
  placeholder?: string;
  colors: RoostColors;
  styles: RoostStyles;
  onSubmitEditing?: () => void;
  multiline?: boolean;
  flex?: boolean;
}) {
  const { value, onChangeText, placeholder, colors, styles, onSubmitEditing, multiline, flex } = props;
  return (
    <TextInput
      style={[styles.input, flex ? { flex: 1, minWidth: 120 } : null, multiline ? { minHeight: 60, textAlignVertical: "top" as const } : null]}
      value={value}
      onChangeText={onChangeText}
      onSubmitEditing={onSubmitEditing}
      placeholder={placeholder}
      placeholderTextColor={colors.foregroundMuted}
      multiline={multiline}
    />
  );
}

export function ErrorLine({ error, styles }: { error: unknown; styles: RoostStyles }) {
  if (!error) return null;
  const msg = error instanceof Error ? error.message : String(error);
  return <Text style={styles.error}>{msg}</Text>;
}

export function Row({ styles, children }: { styles: RoostStyles; children: React.ReactNode }) {
  return <View style={styles.row}>{children}</View>;
}
