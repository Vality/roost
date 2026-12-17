import { useRpc } from "@getpaseo/plugin/client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Text, View } from "react-native";
import { roostSetupRpc } from "../shared/rpc";
import { Btn, ErrorLine, Field, pill, Row, type RoostColors, type RoostStyles } from "./ui";

const SETUP_KEY = ["roost", "setup"] as const;

type SetupStatus = { enabled?: boolean; active?: boolean; summary?: string };

type SetupMutation = { action: "start" } | { action: "say"; text: string } | { action: "save" } | { action: "cancel" };

export function SetupTab(props: { c: RoostColors; styles: RoostStyles }) {
  const { c, styles } = props;
  const rpc = useRpc(roostSetupRpc);
  const qc = useQueryClient();
  const [text, setText] = useState("");
  const [reply, setReply] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const status = useQuery({
    queryKey: SETUP_KEY,
    queryFn: () => rpc({ action: "status" }),
  });
  const act = useMutation({
    mutationFn: (v: SetupMutation) => {
      if (v.action === "start") return rpc({ action: "start" });
      if (v.action === "say") return rpc({ action: "say", text: v.text });
      if (v.action === "save") return rpc({ action: "save" });
      return rpc({ action: "cancel" });
    },
    onSuccess: async (data, v) => {
      const r = data?.result ?? {};
      if (v.action === "start" || v.action === "say") setReply(typeof r.reply === "string" ? r.reply : null);
      if (v.action === "save") setNotice(typeof r.message === "string" ? r.message : "Saved.");
      if (v.action === "cancel") { setNotice("Setup cancelled."); setReply(null); }
      await qc.invalidateQueries({ queryKey: SETUP_KEY });
    },
  });

  const s: SetupStatus = status.data?.result ?? {};

  const submitSay = () => {
    const t = text.trim();
    if (!t) return;
    setText("");
    act.mutate({ action: "say", text: t });
  };

  return (
    <View>
      <ErrorLine error={status.error} styles={styles} />
      <ErrorLine error={act.error} styles={styles} />
      <View style={styles.card}>
        <Row styles={styles}>
          <Text style={styles.sub}>Setup steward</Text>
          <Text style={[styles.muted, pill(s.active ? c.statusSuccess : c.surface2)]}>
            {s.active ? "interview active" : "idle"}
          </Text>
          {s.enabled === false ? <Text style={[styles.muted, pill(c.statusDanger)]}>disabled</Text> : null}
        </Row>
        <Text style={styles.text}>{s.summary ?? "…"}</Text>
        <Row styles={styles}>
          <Btn
            label="Start interview"
            onPress={() => { setNotice(null); act.mutate({ action: "start" }); }}
            styles={styles}
            primary={!s.active}
          />
          <Btn label="Save" onPress={() => act.mutate({ action: "save" })} styles={styles} />
          <Btn label="Cancel" onPress={() => act.mutate({ action: "cancel" })} styles={styles} />
        </Row>
      </View>

      {reply ? (
        <View style={styles.card}>
          <Text style={styles.muted}>Reply</Text>
          <Text style={styles.text}>{reply}</Text>
        </View>
      ) : null}
      {notice ? <Text style={styles.ok}>{notice}</Text> : null}

      <Row styles={styles}>
        <Field
          value={text}
          onChangeText={setText}
          onSubmitEditing={submitSay}
          placeholder="Answer the setup steward"
          colors={c}
          styles={styles}
          flex
        />
        <Btn label="Say" onPress={submitSay} styles={styles} />
      </Row>
    </View>
  );
}
