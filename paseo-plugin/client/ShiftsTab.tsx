import { useRpc } from "@getpaseo/plugin/client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Text, View } from "react-native";
import { roostShiftsRpc } from "../shared/rpc";
import { Btn, ErrorLine, pill, Row, type RoostColors, type RoostStyles } from "./ui";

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

export function ShiftsTab(props: { c: RoostColors; styles: RoostStyles }) {
  const { c, styles } = props;
  const rpc = useRpc(roostShiftsRpc);
  const qc = useQueryClient();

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
    onSuccess: async () => { await invalidate(); },
  });

  const s: ShiftsStatus = status.data?.result ?? {};
  const shifts: Shift[] = s.shifts ?? [];
  const vote: VoteState = s.vote ?? {};
  const tally: Record<string, number> = s.tally ?? {};
  const votes: Record<string, string> = vote.votes ?? {};
  const voteCount = Object.keys(votes).length;
  const activeShift = shifts.find((x) => x.id === s.active);

  return (
    <View>
      <ErrorLine error={status.error} styles={styles} />
      <ErrorLine error={mutate.error} styles={styles} />
      <View style={styles.card}>
        <Text style={styles.sub}>Shifts {s.enabled === false ? "(disabled)" : ""}</Text>
        <Text style={styles.text}>
          Active: {activeShift ? `${activeShift.name} (${activeShift.id})` : (s.active ?? "none")}
        </Text>
        <Text style={styles.muted}>
          policy {s.policy ?? "?"} · next in {s.time_to_next_shift ?? "?"}s · queued {s.queued ?? 0}
        </Text>
        <Row styles={styles}>
          <Btn label="Next shift" onPress={() => mutate.mutate({ action: "next" })} styles={styles} />
        </Row>
      </View>

      <Text style={styles.sub}>Shift list</Text>
      {shifts.map((sh) => {
        const isActive = sh.id === s.active;
        return (
          <View key={sh.id} style={styles.card}>
            <Row styles={styles}>
              <Text style={[styles.text, { fontWeight: "600" }]}>{sh.name}</Text>
              <Text style={styles.muted}>{sh.id}</Text>
              {isActive ? <Text style={[styles.muted, pill(c.statusSuccess)]}>active</Text> : null}
              {tally[sh.id] ? <Text style={[styles.muted, pill(c.accent)]}>{tally[sh.id]} votes</Text> : null}
            </Row>
            {sh.description ? <Text style={styles.muted}>{sh.description}</Text> : null}
            <Text style={styles.muted}>
              birds: {(sh.birds ?? []).join(", ") || "none"}{sh.length_seconds ? ` · ${sh.length_seconds}s` : ""}
            </Text>
            <Row styles={styles}>
              <Btn
                label={isActive ? "Active" : "Set"}
                disabled={isActive}
                onPress={() => mutate.mutate({ action: "setShift", shift: sh.id })}
                styles={styles}
              />
              {vote.open ? (
                <Btn
                  label={`Vote ${sh.name}`}
                  onPress={() => mutate.mutate({ action: "castVote", shift: sh.id })}
                  styles={styles}
                />
              ) : null}
            </Row>
          </View>
        );
      })}

      <View style={styles.card}>
        <Text style={styles.sub}>Vote {vote.open ? "(open)" : "(closed)"}</Text>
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
              <Text style={styles.muted}>No votes yet.</Text>
            )}
            <Row styles={styles}>
              <Btn label="Cast vote (my shift)" onPress={() => mutate.mutate({ action: "castVote" })} styles={styles} />
              <Btn label="Close vote" onPress={() => mutate.mutate({ action: "closeVote" })} styles={styles} primary />
            </Row>
          </>
        ) : (
          <Row styles={styles}>
            <Btn label="Open vote" onPress={() => mutate.mutate({ action: "openVote" })} styles={styles} />
          </Row>
        )}
      </View>
    </View>
  );
}
