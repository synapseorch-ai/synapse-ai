"use client";

/*
 * /apps (was /mcp-servers) — its own screen, not a branch of SettingsView.
 *
 * McpServersTab took 12 props, every one of them drilled from the 1,087-line
 * component that also owned the Models tab's forty key fields. Its state was
 * never shared with anything else, so it lives here now: the drafts, the
 * connect/reconnect/delete flows, and the OAuth listener.
 *
 * The OAuth listener is why this is a component and not a hook. A remote MCP
 * server authorises in a popup, which posts back a MESSAGE to whoever opened
 * it, and the handler has to outlive the popup round trip. In SettingsView it
 * survived tab switches by virtue of the parent never unmounting; here the
 * screen itself is what stays mounted for the duration, which is the same
 * guarantee with a much smaller thing making it.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useDispatch } from "react-redux";

import { ConfirmDialog, type ToastTone } from "@/components/ui";
import type { AppDispatch } from "@/store";
import { addMcpServer, removeMcpServer, setMcpServers, updateMcpServerStatus } from "@/store/settingsSlice";

import { McpServersTab, type McpNotice } from "./McpServersTab";
import { StdioPolicy } from "./StdioPolicy";
import { useSettingsData } from "./hooks/useSettingsData";

type DraftServer = {
    name: string;
    label: string;
    server_type: "stdio" | "remote";
    command: string;
    args: string;
    env: { key: string; value: string }[];
    url: string;
    token: string;
};

const EMPTY_DRAFT: DraftServer = {
    name: "",
    label: "",
    server_type: "stdio",
    command: "",
    args: "",
    env: [],
    url: "",
    token: "",
};

/** After a sign-in comes back: how often, and how many times, to ask the server whether the app connected. */
const CONNECT_CHECK_MS = 1_500;
const CONNECT_CHECKS = 14;

export function McpServersScreen() {
    const dispatch = useDispatch<AppDispatch>();
    const { mcpServers, loading } = useSettingsData();

    /*
     * One notice, rendered inline above the server list rather than as the
     * kit's floating Toast. Half the messages here are instructions the user
     * has to act on — "complete OAuth in the popup", "use Retry to reconnect" —
     * and those must not fade out of the corner of the screen.
     */
    const [notice, setNotice] = useState<McpNotice | null>(null);
    const show = useCallback(
        (message: string, tone: ToastTone = "success") => setNotice({ message, tone }),
        [],
    );

    const [draft, setDraft] = useState<DraftServer>(EMPTY_DRAFT);
    const [isConnecting, setIsConnecting] = useState(false);
    const [lastConnected, setLastConnected] = useState<boolean | null>(null);
    const [pendingServerName, setPendingServerName] = useState<string | null>(null);
    const [confirmDelete, setConfirmDelete] = useState<string | null>(null);

    // The sign-in window this screen opened last, and the app it is for.
    const signIn = useRef<{ name: string; opened: Window | null } | null>(null);
    const openSignIn = (name: string, url: string) => {
        signIn.current = { name, opened: window.open(url, "_blank") };
    };

    /*
     * The popup posts back here when the user finishes authorising. Registered
     * once for the life of the screen — a listener added per render would miss
     * the message that arrives between two of them.
     *
     * Any page can post a message to this window, so one counts only from the
     * window opened above, and it only says that the sign-in came back.
     * Whether the app connected is read from the server: the connection is made
     * after the popup's page is sent, and it can still fail (F1912). The
     * sender's origin can't be compared with this page's: a provider redirects
     * to the backend's own port, so the two are never the same.
     */
    const handleOAuthMessage = useCallback(
        async (event: MessageEvent) => {
            const current = signIn.current;
            if (event.data?.type !== "MCP_OAUTH_COMPLETE") return;
            if (!current?.opened || event.source !== current.opened) return;
            const refused = event.data.success !== true;
            // A refused page is read once: it may be a reload of one that worked.
            for (let attempt = 0; attempt < (refused ? 1 : CONNECT_CHECKS); attempt += 1) {
                if (attempt > 0) await new Promise((resolve) => setTimeout(resolve, CONNECT_CHECK_MS));
                if (signIn.current !== current) return; // another sign-in was opened, or this one was settled
                try {
                    const res = await fetch("/api/mcp/servers");
                    const servers = res.ok ? await res.json() : null;
                    if (!Array.isArray(servers)) continue;
                    dispatch(setMcpServers(servers));
                    if (servers.find((s) => s.name === current.name)?.status !== "connected") continue;
                } catch {
                    continue;
                }
                signIn.current = null;
                setPendingServerName(null);
                show(`${current.name} connected via OAuth`);
                return;
            }
            if (signIn.current !== current) return;
            signIn.current = null;
            setPendingServerName(null);
            show(
                refused
                    ? `OAuth failed: ${String(event.data.error || "the sign-in was refused")}`
                    : `${current.name} signed in, but it hasn't connected yet. Use Retry to try again.`,
                refused ? "danger" : "warning",
            );
        },
        [dispatch, show],
    );

    useEffect(() => {
        window.addEventListener("message", handleOAuthMessage);
        return () => window.removeEventListener("message", handleOAuthMessage);
    }, [handleOAuthMessage]);

    const handleAdd = async () => {
        if (!draft.name) return show("Server name is required.", "danger");
        // Its tools are named after it, so it holds to a tool name's characters (F1460); the server says the same.
        if (!/^[A-Za-z0-9_-]{1,32}$/.test(draft.name))
            return show("The short id may hold only letters, digits, - and _, up to 32 of them (e.g. github-prod).", "danger");
        if (draft.server_type === "stdio" && !draft.command)
            return show("Command is required for local servers.", "danger");
        if (draft.server_type === "remote" && !draft.url)
            return show("URL is required for remote servers.", "danger");

        // Quoted arguments survive the split, so a path with a space in it works.
        const argsList =
            draft.args.match(/(?:[^\s"]+|"[^"]*")+/g)?.map((s) => s.replace(/^"|"$/g, "")) || [];
        const envObj = draft.env.reduce<Record<string, string>>((acc, curr) => {
            if (curr.key) acc[curr.key] = curr.value;
            return acc;
        }, {});

        setIsConnecting(true);
        try {
            const res = await fetch("/api/mcp/servers", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    name: draft.name,
                    label: draft.label,
                    server_type: draft.server_type,
                    command: draft.command,
                    args: argsList,
                    env: envObj,
                    url: draft.url,
                    token: draft.token,
                }),
            });

            if (!res.ok) {
                const err = await res.json();
                // A refused field arrives as a list of {msg} (422), not as text.
                const said = Array.isArray(err.detail)
                    ? err.detail.map((d: { msg?: string }) => (d.msg || "").replace(/^Value error, /, "")).join(" ")
                    : err.detail;
                show(`Error: ${said || "Unknown error"}`, "danger");
                return;
            }

            const data = await res.json();
            dispatch(addMcpServer(data.config));
            const submittedName = draft.name;
            setDraft(EMPTY_DRAFT);

            if (data.status === "oauth_pending") {
                setLastConnected(false);
                setPendingServerName(submittedName);
                show("OAuth required — opening browser. Return here once authorised.", "warning");
                if (data.auth_url) openSignIn(submittedName, data.auth_url);
            } else if (data.connected) {
                setLastConnected(true);
                show("Server connected and saved");
            } else if (data.config?.status === "connecting") {
                // Still connecting after the add's wait, and carrying on in the
                // background (U61): watch the list until it is connected, as
                // an OAuth add does, rather than tell the person to Retry a
                // server that is about to work.
                setLastConnected(null);
                setPendingServerName(submittedName);
                show(data.message || "Saved — still connecting.", "warning");
            } else {
                // Saved but not connected is neither success nor failure: the
                // config is persisted, and the server says why and what next.
                setLastConnected(false);
                show(data.message || "Config saved. Use Retry to reconnect.", "warning");
            }
        } catch {
            show("Failed to reach backend. Is it running?", "danger");
        } finally {
            setIsConnecting(false);
        }
    };

    const handleReconnect = async (name: string) => {
        try {
            dispatch(updateMcpServerStatus({ name, status: "connecting" }));
            const res = await fetch(`/api/mcp/servers/${encodeURIComponent(name)}/reconnect`, { method: "POST" });
            const data = await res.json();

            if (data.connected) {
                dispatch(updateMcpServerStatus({ name, status: "connected" }));
                show(`${name} reconnected`);
            } else if (data.needs_oauth && data.auth_url) {
                setPendingServerName(name);
                openSignIn(name, data.auth_url);
                show(`Re-authenticating ${name} — complete OAuth in the popup.`, "warning");
            } else {
                dispatch(updateMcpServerStatus({ name, status: "disconnected" }));
                // The server's own reason when it gave one: a local server's last line, say (F1461).
                show(data.message || `Could not connect to ${name}. Try re-adding the server.`, "warning");
            }
        } catch {
            dispatch(updateMcpServerStatus({ name, status: "disconnected" }));
            show("Reconnect failed.", "danger");
        }
    };

    const confirmDeleteServer = async () => {
        if (!confirmDelete) return;
        try {
            const res = await fetch(`/api/mcp/servers/${encodeURIComponent(confirmDelete)}`, { method: "DELETE" });
            if (res.ok) dispatch(removeMcpServer(confirmDelete));
        } catch {
            show("Could not remove the server.", "danger");
        } finally {
            setConfirmDelete(null);
        }
    };

    return (
        <>
            <McpServersTab
                mcpServers={mcpServers}
                // Was hard-wired to `false` in SettingsView — `setLoadingMcp`
                // existed and was never called, so this spinner had never once
                // rendered. The store's own flag is what it always meant.
                loadingMcp={loading}
                isConnecting={isConnecting}
                lastConnected={lastConnected}
                pendingServerName={pendingServerName}
                onPendingResolved={() => setPendingServerName(null)}
                draftMcpServer={draft}
                setDraftMcpServer={setDraft}
                onAddServer={handleAdd}
                onDeleteServer={(name) => setConfirmDelete(name)}
                onReconnectServer={handleReconnect}
                notice={notice}
                onNotice={show}
            >
                <StdioPolicy />
            </McpServersTab>

            <ConfirmDialog
                open={!!confirmDelete}
                onClose={() => setConfirmDelete(null)}
                onConfirm={confirmDeleteServer}
                title="Remove this app?"
                description={
                    <>
                        <span className="font-mono">{confirmDelete}</span> will be disconnected and
                        its tools will stop being offered to agents.
                    </>
                }
                confirmLabel="Remove"
            />
        </>
    );
}
