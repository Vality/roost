import { useRpc } from "@getpaseo/plugin/client";
import { Icon, useToast } from "@getpaseo/plugin/client/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Text, View } from "react-native";
import { roostShiftsRpc } from "../shared/rpc";
import { Btn, Chip, ErrorLine, SPACE, type RoostColors, type RoostStyles } from "./ui";

const SHIFTS_KEY = ["roost", "shifts"] as const;

type Shift = { id: string; name: string; birds?: string[]; length_seconds?: number; description?: string };

type VoteState = {
  open?: boolean;
  started_at?: string | null;
  closes_at?: string | null;
  votes?: Record<string, string>;
  callers?: string[];
  reason?: string;
};

type ShiftsStatus = {
  enabled?: boolean;
  policy?: string;
  active?: string | null;
  changed_at?: string | null;
  time_to_next_shift?: number;
  shifts?: Shift[];
  vote?: VoteState;
  tally?: Record<string, number>;
  queued?: number;
};

type ShiftsMutation =
  | { action: "next" }
  | { action: "openVote" }
  | { action: "closeVote" }
  | { action: "castVote"; shift?: string }
  | { action: "setShift"; shift: string };

function duration(secs?: number): string {
  if (secs === undefined || secs === null) return "—";
  if (secs < 60) return `${secs}s`;
  if (secs < 3600) return `${Math.round(secs / 60)}m`;
  return `${(secs / 3600).toFixed(secs % 3600 === 0 ? 0 : 1)}h`;
}

/** Shifts: the current shift, a guided "pick the next shift" form with validation, and the vote flow. */
export function ShiftsTab(props: { c: RoostColors; styles: RoostStyles }) {
  const { styles } = props;
  const p = styles.p;
  const rpc = useRpc(roostShiftsRpc);
  const qc = useQueryClient();
  const toast = useToast();

  const status = useQuery({
    queryKey: SHIFTS_KEY,
    queryFn: () => rpc({ action: "status" }),
  });
  const invalidate = () => qc.invalidateQueries({ queryKey: SHIFTS_KEY });
  const mutate = useMutation({
    mutationFn: (v: ShiftsMutation) => {
      if (v.action === "castVote") return rpc(v.shift ? { action: "castVote", shift: v.shift } : { action: "castVote" });
      if (v.action === "setShift") return rpc({ action: "setShift", shift: v.shift });
      return rpc({ action: v.action });
    },
    onSuccess: async (_data, v) => {
      if (v.action === "setShift") toast.show(`Shift set to "${v.shift}"`, { variant: "success" });
      else if (v.action === "next") toast.show("Advanced to the next shift", { variant: "success" });
      await invalidate();
    },
  });

  const s: ShiftsStatus = status.data?.result ?? {};
  const shifts: Shift[] = s.shifts ?? [];
  const vote: VoteState = s.vote ?? {};
  const tally: Record<string, number> = s.tally ?? {};
  const votes: Record<string, string> = vote.votes ?? {};
  const voteCount = Object.keys(votes).length;
  const activeShift = shifts.find((x) => x.id === s.active);
  const enabled = s.enabled !== false;

  // The guided form's choice: the shift the operator picked to set next.
  const [choice, setChoice] = useState<string | null>(null);
  const [touched, setTouched] = useState(false);
  const choiceValid = choice !== null && shifts.some((sh) => sh.id === choice);
  const choiceError = touched && !choice ? (shifts.length === 0 ? "No shifts are defined — add shifts to roost.yaml first." : "Pick a shift below.") : null;
  const submitChoice = () => {
    setTouched(true);
    if (!choiceValid || !choice) return;
    mutate.mutate({ action: "setShift", shift: choice });
  };

  return (
    <View style={{ gap: SPACE[3] }}>
      <ErrorLine error={status.error} styles={styles} />
      <ErrorLine error={mutate.error} styles={styles} />

      {/* Current shift card. */}
      <View style={styles.card}>
        <View style={styles.rowNoWrap}>
          <Icon name="Clock" size={15} color={p.foreground} />
          <Text style={[styles.sub, { flex: 1 }]}>Current shift</Text>
          {!enabled ? <Chip label="disabled" color={p.statusDanger} ink={p.surface0} styles={styles} /> : null}
        </View>
        <Text style={styles.textStrong}>
          {activeShift ? `${activeShift.name} (${activeShift.id})` : (s.active ?? "none")}
        </Text>
        <View style={styles.row}>
          <Chip label={`policy ${s.policy ?? "?"}`} color={p.surface2} ink={p.foregroundMuted} styles={styles} />
          <Chip label={`next in ${duration(s.time_to_next_shift)}`} color={p.surface2} ink={p.foregroundMuted} styles={styles} />
          <Chip label={`queued ${s.queued ?? 0}`} color={p.surface2} ink={p.foregroundMuted} styles={styles} />
        </View>
        {activeShift?.description ? <Text style={styles.muted}>{activeShift.description}</Text> : null}
        {activeShift?.birds?.length ? (
          <Text style={styles.muted}><Text style={{ color: p.foreground }}>birds </Text>{activeShift.birds.join(", ")}</Text>
        ) : null}
        <View style={styles.row}>
          <Btn
            icon="SkipForward"
            label="Advance to next shift"
            onPress={() => mutate.mutate({ action: "next" })}
            styles={styles}
            small
            outline
            disabled={!enabled || shifts.length === 0}
          />
        </View>
        {!enabled ? <Text style={styles.fieldHint}>Shifts are disabled in roost.yaml (enable `shifts:` to use them).</Text> : null}
      </View>

      {/* Guided setup: pick the next shift. */}
      <View style={styles.card}>
        <View style={styles.rowNoWrap}>
          <Icon name="Sparkles" size={15} color={p.foreground} />
          <Text style={[styles.sub, { flex: 1 }]}>Set the next shift</Text>
        </View>
        <Text style={styles.fieldHint}>
          1. Pick the shift the room should run next. 2. Confirm. Birds listed under the shift are the ones on duty.
        </Text>
        {shifts.length === 0 ? (
          <Text style={styles.muted}>No shifts are defined in roost.yaml.</Text>
        ) : (
          <View style={{ gap: SPACE[1.5] }}>
            {shifts.map((sh) => {
              const isActive = sh.id === s.active;
              const picked = choice === sh.id;
              return (
                <Btn
                  key={sh.id}
                  label={`${sh.name}${isActive ? " · active" : ""}`}
                  icon={picked ? "CircleCheck" : "Circle"}
                  onPress={() => setChoice(sh.id)}
                  styles={styles}
                  outline={!picked}
                  primary={picked}
                  disabled={!enabled}
                  accessibilityLabel={`Choose shift ${sh.name}`}
                />
              );
            })}
          </View>
        )}
        {choiceError ? <Text style={styles.fieldError}>{choiceError}</Text> : null}
        {choiceValid && choice === s.active ? (
          <Text style={styles.fieldHint}>That shift is already active — setting it again is harmless.</Text>
        ) : null}
        <View style={styles.row}>
          <Btn
            icon="Check"
            label={choiceValid ? `Set shift to ${shiftName(shifts, choice)}` : "Set shift"}
            onPress={submitChoice}
            styles={styles}
            primary
            small
            disabled={!enabled || mutate.isPending}
          />
          {choice ? <Btn label="Clear" onPress={() => { setChoice(null); setTouched(false); }} styles={styles} small outline /> : null}
        </View>
        <ErrorLine error={mutate.error} styles={styles} />
      </View>

      {/* Shift list. */}
      <View style={{ gap: SPACE[2] }}>
        <Text style={styles.sub}>Shift list</Text>
        {shifts.map((sh) => {
          const isActive = sh.id === s.active;
          return (
            <View key={sh.id} style={styles.card}>
              <View style={styles.row}>
                <Text style={styles.textStrong}>{sh.name}</Text>
                <Chip label={sh.id} color={p.surface2} ink={p.foregroundMuted} styles={styles} />
                {isActive ? <Chip label="active" color={p.statusSuccess} ink={p.surface0} styles={styles} /> : null}
                {tally[sh.id] ? <Chip label={`${tally[sh.id]} votes`} color={p.surface2} ink={p.accent} styles={styles} /> : null}
              </View>
              {sh.description ? <Text style={styles.muted}>{sh.description}</Text> : null}
              <Text style={styles.muted}>
                <Text style={{ color: p.foreground }}>birds </Text>{(sh.birds ?? []).join(", ") || "none"}
                {sh.length_seconds ? ` · ${duration(sh.length_seconds)}` : ""}
              </Text>
              {vote.open ? (
                <View style={styles.row}>
                  <Btn
                    icon="Vote"
                    label={`Vote for ${sh.name}`}
                    onPress={() => mutate.mutate({ action: "castVote", shift: sh.id })}
                    styles={styles}
                    small
                    outline
                  />
                </View>
              ) : null}
            </View>
          );
        })}
      </View>

      {/* Vote card. */}
      <View style={styles.card}>
        <View style={styles.rowNoWrap}>
          <Icon name="Vote" size={15} color={p.foreground} />
          <Text style={[styles.sub, { flex: 1 }]}>Shift vote</Text>
          <Chip
            label={vote.open ? "open" : "closed"}
            color={vote.open ? p.statusSuccess : p.surface2}
            ink={vote.open ? p.surface0 : p.foregroundMuted}
            styles={styles}
          />
        </View>
        {vote.open ? (
          <>
            <Text style={styles.muted}>
              {voteCount} vote(s){vote.closes_at ? ` · closes ${vote.closes_at}` : ""}
              {vote.reason ? ` · ${vote.reason}` : ""}
            </Text>
            {Object.keys(tally).length > 0 ? (
              <Text style={styles.text}>
                Tally: {Object.entries(tally).map(([id, n]) => `${id}=${n}`).join(" · ")}
              </Text>
            ) : (
              <Text style={styles.muted}>No votes yet — cast the first one below.</Text>
            )}
            <View style={styles.row}>
              <Btn label="Cast vote (my shift)" onPress={() => mutate.mutate({ action: "castVote" })} styles={styles} small outline />
              <Btn label="Close vote" icon="Lock" onPress={() => mutate.mutate({ action: "closeVote" })} styles={styles} primary small />
            </View>
          </>
        ) : (
          <>
            <Text style={styles.fieldHint}>
              A vote lets birds and users pick the next shift together: open it, votes are cast from the shift list, then close it to apply the winner.
            </Text>
            <View style={styles.row}>
              <Btn icon="Vote" label="Open a vote" onPress={() => mutate.mutate({ action: "openVote" })} styles={styles} small outline disabled={!enabled} />
            </View>
          </>
        )}
      </View>

    </View>
  );
}

function shiftName(shifts: Shift[], id: string | null): string {
  return shifts.find((sh) => sh.id === id)?.name ?? "";
}
