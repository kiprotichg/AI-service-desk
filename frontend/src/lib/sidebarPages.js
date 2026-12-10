import {
  LibraryIcon, MapIcon, PluginIcon, ScheduledIcon, SearchIcon,
} from "../components/Icons.jsx";

/**
 * Pages that can sit in the sidebar or under More (Customize sidebar decides).
 * account: only for signed-in people.
 */
export const SIDEBAR_PAGES = [
  { key: "search", label: "Search chats", Icon: SearchIcon, account: false, hint: "Ctrl K" },
  { key: "library", label: "Library", Icon: LibraryIcon, account: true },
  { key: "plugins", label: "Plugins", Icon: PluginIcon, account: true },
  { key: "scheduled", label: "Scheduled", Icon: ScheduledIcon, account: true },
  { key: "maps", label: "Maps", Icon: MapIcon, account: false },
];

/** The pages this person can use (some need an account). */
export const pagesFor = (signedIn) => SIDEBAR_PAGES.filter((p) => signedIn || !p.account);
