import { createContext, useContext } from "react";

// The signed-in user's plugin switches ({ web_search: true, documents: false, ... }).
// Without an account every plugin counts as on.
export const PluginsContext = createContext({});

/** Whether a plugin is on for this user (unknown or no account: on). */
export function usePlugin(id) {
  return useContext(PluginsContext)[id] !== false;
}
