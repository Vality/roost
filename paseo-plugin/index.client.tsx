import type { PluginClientContext, PluginScreenProps, PluginSidebarItemProps } from "@getpaseo/plugin/client";
import { SidebarRow } from "@getpaseo/plugin/client/ui";
import { RoostPanel } from "./client/RoostPanel";

const SCREEN_ID = "roost";

function RoostSidebarItem({ currentScreen, openScreen }: PluginSidebarItemProps) {
  return (
    <SidebarRow
      icon="MessageCircle"
      label="Roost"
      active={currentScreen?.screenId === SCREEN_ID}
      onPress={() => openScreen({ screenId: SCREEN_ID })}
    />
  );
}

function RoostScreen({ theme, params }: PluginScreenProps) {
  return <RoostPanel theme={theme} params={params} />;
}

export default function contribute(client: PluginClientContext) {
  client.addScreen({ id: SCREEN_ID, title: "Roost", Component: RoostScreen });
  client.addSidebarHeaderItem({ id: "roost", title: "Roost", Component: RoostSidebarItem });
  client.addWorkspacePanel({
    id: "roost",
    title: "Roost",
    icon: "MessageCircle",
    locations: ["workspace"],
    Component: RoostPanel,
  });
  client.addCommandCenterItem({
    id: "roost",
    title: "Roost",
    icon: "MessageCircle",
    keywords: ["roost", "birds", "agents", "room", "chat"],
    context: "workspace",
    onSelect({ openPanel }) {
      openPanel("roost");
    },
  });
  return () => {};
}
