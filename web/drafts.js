// Persisted text drafts for the /app inputs — mirrors paseo-plugin/client/drafts.ts.
//
// Two layers: a module-level map (kept while the page stays loaded, so switching tabs
// does not drop what was typed) and localStorage (kept across reloads). Every storage
// access is guarded: privacy mode / disabled storage must not break typing.
(function () {
  const memory = new Map();
  const PREFIX = "roost:draft:";

  function readStorage(key) {
    try {
      if (typeof localStorage === "undefined" || localStorage === null) return null;
      return localStorage.getItem(PREFIX + key);
    } catch (e) {
      return null;
    }
  }

  function writeStorage(key, value) {
    try {
      if (typeof localStorage === "undefined" || localStorage === null) return;
      if (value) localStorage.setItem(PREFIX + key, value);
      else localStorage.removeItem(PREFIX + key);
    } catch (e) {
      // quota exceeded / privacy mode: the in-memory copy still works
    }
  }

  function loadDraft(key) {
    const cached = memory.get(key);
    if (cached !== undefined) return cached;
    const stored = readStorage(key);
    if (stored !== null) {
      memory.set(key, stored);
      return stored;
    }
    return "";
  }

  function saveDraft(key, value) {
    if (value) memory.set(key, value);
    else memory.delete(key);
    writeStorage(key, value);
  }

  function clearDraft(key) {
    memory.delete(key);
    writeStorage(key, "");
  }

  // Draft keys, namespaced so every input has its own.
  const draftKeys = {
    // Room composer, keyed by channel (each channel keeps its own unsent message).
    room: (channel) => "room:" + (channel || "all"),
    // Tasks tab: the "New task title" field.
    newTaskTitle: "tasks:new-title",
    // Setup tab: the steward answer box.
    setupSay: "setup:say",
  };

  // Bind an input to a draft: restore what was typed, save on every change.
  // Returns the element so callers can chain; clearing on a successful send is
  // done explicitly with clearInputDraft(input, key).
  function bindDraft(input, key) {
    if (!input) return input;
    input.value = loadDraft(key);
    input.addEventListener("input", () => saveDraft(key, input.value));
    return input;
  }

  function clearInputDraft(input, key) {
    clearDraft(key);
    if (input) input.value = "";
  }

  window.RoostDrafts = { loadDraft, saveDraft, clearDraft, draftKeys, bindDraft, clearInputDraft };
})();
