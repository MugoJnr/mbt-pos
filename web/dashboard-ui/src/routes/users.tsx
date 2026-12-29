import { createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AppShell } from "@/components/app-shell";
import { Badge, Button, Card, Input, PageHeader, Table } from "@/components/ui-kit";
import { GET, POST, PUT } from "@/lib/api";
import { notifyError, notifySuccess } from "@/lib/action-feedback";
import { useAuth } from "@/lib/auth";
import { RoleDefaults, UserCapabilities } from "@/components/user-capabilities";

export const Route = createFileRoute("/users")({
  component: Users,
});

const roleTone: Record<string, "gold" | "info" | "ok" | "muted" | "err"> = {
  superadmin: "gold",
  admin: "gold",
  manager: "info",
  cashier: "ok",
  viewer: "muted",
};

function Users() {
  const qc = useQueryClient();
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [pwMsg, setPwMsg] = useState("");
  const [firstName, setFirstName] = useState("");
  const [middleName, setMiddleName] = useState("");
  const [surname, setSurname] = useState("");
  const [nameFormat, setNameFormat] = useState("given_surname");
  const [newUsername, setNewUsername] = useState("");
  const [newEmail, setNewEmail] = useState("");
  const [newPhone, setNewPhone] = useState("");
  const [newUserPassword, setNewUserPassword] = useState("");
  const [ownerPassword, setOwnerPassword] = useState("");
  const [newRole, setNewRole] = useState("cashier");
  const [userMsg, setUserMsg] = useState("");
  const [editing, setEditing] = useState<any>(null);
  const [history, setHistory] = useState<any>(null);
  const [capabilities, setCapabilities] = useState<any>(null);
  const [discountEdit, setDiscountEdit] = useState<any>(null);
  const [discountValue, setDiscountValue] = useState("");
  const { user } = useAuth();
  const role = String(user?.role || "").toLowerCase();
  const actions = Array.isArray(user?.effective_permissions) ? user.effective_permissions.map(String) : null;
  const canViewUsers = actions ? actions.includes("users.view") : role === "manager" || role === "admin" || role === "superadmin";
  const canManageUsers = actions ? actions.includes("users.edit") : role === "admin" || role === "superadmin";
  const usersQ = useQuery({
    queryKey: ["users"],
    queryFn: () => GET<any[]>("/users"),
    enabled: canViewUsers,
    refetchInterval: 4000,
  });
  const sessionsQ = useQuery({
    queryKey: ["sessions"],
    queryFn: () => GET<any>("/sessions"),
    refetchInterval: 15000,
    enabled: canManageUsers,
  });
  const tillQ = useQuery({
    queryKey: ["till-signins"],
    queryFn: () => GET<any>("/till/signins"),
    refetchInterval: 3000,
    enabled: canManageUsers,
  });
  const users = Array.isArray(usersQ.data) ? usersQ.data : [];
  const [userQuery, setUserQuery] = useState("");
  const shownUsers = users.filter((u: any) => {
    const q = userQuery.trim().toLowerCase();
    if (!q) return true;
    return [u.full_name, u.username, u.role].some((part) => String(part || "").toLowerCase().includes(q));
  });
  const err = usersQ.data && !Array.isArray(usersQ.data) ? (usersQ.data as any).error : null;

  return (
    <AppShell title="Users & Access">
      <PageHeader
        eyebrow="Admin"
        title="Users & Access"
        description="Change your own password here. An admin can add a staff account. Ending a till sign-in asks that till to return to the login screen."
      />

      {role === "superadmin" ? <RoleDefaults /> : null}
      <Card className="mb-4">
        <div className="p-4 space-y-3">
          <div className="text-sm font-semibold text-text">Change password</div>
          <div className="grid gap-2 sm:grid-cols-2">
            <input
              type="password"
              value={currentPassword}
              onChange={(e) => setCurrentPassword(e.target.value)}
              placeholder="Current password"
              className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text"
            />
            <input
              type="password"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              placeholder="New password"
              className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text"
            />
            <input
              type="password"
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              placeholder="Confirm new password"
              className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text"
            />
          </div>
          <Button
            onClick={async () => {
              setPwMsg("");
              const res = await POST<any>("/account/password", {
                current_password: currentPassword,
                new_password: newPassword,
                confirm_password: confirmPassword,
              });
              if (res?.success) {
                setPwMsg("Password changed.");
                setCurrentPassword("");
                setNewPassword("");
                setConfirmPassword("");
              } else {
                setPwMsg(res?.error || "Could not change password");
              }
            }}
          >
            Save password
          </Button>
          {pwMsg ? <div className="text-sm text-text2">{pwMsg}</div> : null}
        </div>
      </Card>

      {canManageUsers ? (
      <>
      <Card className="mb-4">
        <div className="p-4 space-y-3">
          <div className="text-sm font-semibold text-text">Add a person</div>
          <div className="grid gap-2 sm:grid-cols-2">
            <input value={firstName} onChange={(e) => setFirstName(e.target.value)} placeholder="First name" className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text" />
            <input value={middleName} onChange={(e) => setMiddleName(e.target.value)} placeholder="Middle name (optional)" className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text" />
            <input value={surname} onChange={(e) => setSurname(e.target.value)} placeholder="Surname" className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text" />
            <select value={nameFormat} onChange={(e) => setNameFormat(e.target.value)} className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text">
              <option value="given_surname">Display: First Surname</option>
              <option value="surname_given">Display: Surname First</option>
              <option value="given_middle_surname">Display: First Middle Surname</option>
            </select>
            <input value={newUsername} onChange={(e) => setNewUsername(e.target.value)} placeholder="Username" className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text" />
            <input value={newEmail} onChange={(e) => setNewEmail(e.target.value)} placeholder="Email (optional)" className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text" />
            <input value={newPhone} onChange={(e) => setNewPhone(e.target.value)} placeholder="Phone (optional)" className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text" />
            <input type="password" value={newUserPassword} onChange={(e) => setNewUserPassword(e.target.value)} placeholder="Password" className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text" />
            <select value={newRole} onChange={(e) => setNewRole(e.target.value)} className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text">
              <option value="cashier">Cashier</option>
              <option value="manager">Manager</option>
              <option value="admin">Admin</option>
              {role === "superadmin" ? <option value="superadmin">Super Admin</option> : null}
            </select>
            {newRole === "superadmin" ? (
              <input type="password" value={ownerPassword} onChange={(e) => setOwnerPassword(e.target.value)} placeholder="Your password" className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text" />
            ) : null}
          </div>
          <Button
            onClick={async () => {
              setUserMsg("");
              const res = await POST<any>("/users", {
                first_name: firstName,
                middle_name: middleName,
                surname,
                name_format: nameFormat,
                username: newUsername,
                email: newEmail,
                phone: newPhone,
                password: newUserPassword,
                role: newRole,
                current_password: ownerPassword,
              });
              if (res?.success) {
                const created = res.display_name ? `${res.display_name} was created.` : "Account created.";
                setUserMsg(created);
                notifySuccess(created);
                setFirstName("");
                setMiddleName("");
                setSurname("");
                setNewUsername("");
                setNewEmail("");
                setNewPhone("");
                setNewUserPassword("");
                setOwnerPassword("");
                qc.invalidateQueries({ queryKey: ["users"] });
              } else {
                const reason = res?.error || "Could not create that account.";
                setUserMsg(reason);
                notifyError(reason);
              }
            }}
          >
            Create account
          </Button>
          {userMsg ? <div className="text-sm text-text2">{userMsg}</div> : null}
        </div>
      </Card>

      <Card className="mb-4">
        <div className="p-4">
          <div className="mb-1 text-sm font-semibold text-text">Till sign-ins</div>
          <div className="mb-3 text-xs text-text2">
            End sign-in returns that person to the MBT POS login screen. It does not revoke the license.
          </div>
          {tillQ.isLoading ? (
            <div className="text-sm text-text2">Loading till sign-ins…</div>
          ) : (
            <Table head={["Person", "Role", "State", "Since", ""]}>
              {(Array.isArray(tillQ.data?.signins) ? tillQ.data.signins : [])
                .filter((s: any) => s.state !== "signed_out")
                .map((s: any) => (
                  <tr key={s.id}>
                    <td className="px-4 py-2.5 text-text">{s.full_name || s.username}</td>
                    <td className="px-4 py-2.5 text-text2">{s.role}</td>
                    <td className="px-4 py-2.5 text-xs text-text2">
                      {s.state === "pending"
                        ? "Pending — till has not signed out yet"
                        : s.state === "offline"
                          ? "Till offline"
                          : "Signed in on the till"}
                    </td>
                    <td className="px-4 py-2.5 text-xs text-text2">{String(s.started_at || "").slice(0, 16)}</td>
                    <td className="px-4 py-2.5">
                      <Button
                        variant="ghost"
                        disabled={s.state === "pending"}
                        onClick={async () => {
                          const res = await POST<any>(`/till/signins/${s.id}/end`);
                          if (res?.error) setUserMsg(res.error);
                          qc.invalidateQueries({ queryKey: ["till-signins"] });
                        }}
                      >
                        {s.state === "pending" ? "Pending" : "End till sign-in"}
                      </Button>
                    </td>
                  </tr>
                ))}
            </Table>
          )}
        </div>
      </Card>

      <Card className="mb-4">
        <div className="p-4">
          <div className="mb-3 text-sm font-semibold text-text">Web dashboard sign-ins</div>
          {sessionsQ.isLoading ? (
            <div className="text-sm text-text2">Loading sessions…</div>
          ) : (
            <Table head={["Account", "Role", "Where", "Since", ""]}>
              {(Array.isArray(sessionsQ.data?.sessions) ? sessionsQ.data.sessions : []).map((s: any) => (
                <tr key={s.id}>
                  <td className="px-4 py-2.5 text-text">{s.full_name || s.username}</td>
                  <td className="px-4 py-2.5 text-text2">{s.role}</td>
                  <td className="px-4 py-2.5 text-xs text-text2">{s.ip || "this till"}</td>
                  <td className="px-4 py-2.5 text-xs text-text2">{String(s.created_at || "").slice(0, 16)}</td>
                  <td className="px-4 py-2.5">
                    <Button
                      variant="ghost"
                      onClick={async () => {
                        const res = await POST<any>(`/sessions/${s.id}/revoke`);
                        if (res?.error) setUserMsg(res.error);
                        qc.invalidateQueries({ queryKey: ["sessions"] });
                      }}
                    >
                      Log out
                    </Button>
                  </td>
                </tr>
              ))}
            </Table>
          )}
        </div>
      </Card>
      </>
      ) : null}

      <Card>
        {!canViewUsers ? (
          <div className="py-12 text-center text-sm text-text2">
            Account administration is limited to a manager or above. You can still change your own password.
          </div>
        ) : usersQ.isLoading ? (
          <div className="py-12 text-center text-sm text-text2">Loading users…</div>
        ) : err ? (
          <div className="py-12 text-center text-sm text-err">{String(err)}</div>
        ) : (
          <>
          <div className="flex gap-2 p-3">
            <Input value={userQuery} onChange={(e) => setUserQuery(e.target.value)} placeholder="Search name, username, or role" />
            <Button variant="secondary" onClick={() => setUserQuery("")}>Clear</Button>
          </div>
          <Table head={["Name", "Username", "Role", "Status", "Last Login", ""]}>
            {shownUsers.length === 0 ? (
              <tr><td className="px-4 py-4 text-text2" colSpan={6}>No staff match that search.</td></tr>
            ) : null}
            {shownUsers.map((u: any) => {
              let tabs = 0;
              try {
                const p = u.tab_permissions
                  ? typeof u.tab_permissions === "string"
                    ? JSON.parse(u.tab_permissions)
                    : u.tab_permissions
                  : [];
                tabs = Array.isArray(p) ? p.length : 0;
              } catch {
                tabs = 0;
              }
              return (
                <tr key={u.id}>
                  <td className="px-4 py-2.5 text-text font-medium">
                    {u.public_name || u.username}
                    {u.identity_status && u.identity_status !== "complete" ? (
                      <div className="text-xs text-text2">{u.account_kind === "service" ? "Service account" : "Identity incomplete"}</div>
                    ) : null}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-xs text-text2">{u.username}</td>
                  <td className="px-4 py-2.5">
                    <Badge tone={roleTone[u.role] || "muted"}>
                      {String(u.role || "").toUpperCase()}
                    </Badge>
                    {tabs > 0 ? (
                      <span className="ml-2 text-xs text-text2">{tabs} tabs</span>
                    ) : null}
                    {Number(u.capability_customized || 0) === 1 ? (
                      <span className="ml-2 text-xs text-gold">Individual overrides</span>
                    ) : null}
                  </td>
                  <td className="px-4 py-2.5">
                    <Badge tone={u.is_active ? "ok" : "muted"}>
                      {u.is_active ? "Active" : "Inactive"}
                    </Badge>
                  </td>
                  <td className="px-4 py-2.5 text-xs text-text2">
                    {(u.last_login || "Never").toString().slice(0, 16)}
                  </td>
                  <td className="px-4 py-2.5">
                    {canManageUsers ? (
                      <div className="flex max-w-[460px] flex-wrap items-center gap-2">
                        {String(u.role) !== "superadmin" || role === "superadmin" ? (
                          <select
                            aria-label={`Role for ${u.username}`}
                            value={String(u.role || "cashier")}
                            className="h-9 rounded-lg border border-border bg-input px-2 text-xs text-text"
                            onChange={async (e) => {
                              const next = e.target.value;
                              const saved = await PUT<any>(`/users/${u.id}`, {
                                role: next,
                                current_password: ownerPassword,
                              });
                              if (!saved?.success) {
                                setUserMsg(saved?.error || "The role was not changed.");
                                return;
                              }
                              const roleSaved = `${u.public_name || u.username} is now ${next}.`;
                              setUserMsg(roleSaved);
                              notifySuccess(roleSaved);
                              await qc.invalidateQueries({ queryKey: ["users"] });
                            }}
                          >
                            <option value="cashier">Cashier</option>
                            <option value="manager">Manager</option>
                            <option value="admin">Admin</option>
                            {role === "superadmin" ? <option value="superadmin">Super Admin</option> : null}
                          </select>
                        ) : null}
                        <Button variant="ghost" onClick={() => setEditing(u)}>Edit</Button>
                        <Button variant="ghost" onClick={async () => {
                          const res = await GET<any>(`/users/${u.id}/history`);
                          setHistory(res?.error ? { error: res.error } : res);
                        }}>History</Button>
                        <Button variant="ghost" onClick={() => setCapabilities(u)}>Capabilities</Button>
                        {String(u.role) !== "superadmin" ? (
                          <Button
                            variant="ghost"
                            title="Largest discount this person may give, as a percent of the sale"
                            onClick={() => {
                              setDiscountEdit(u);
                              setDiscountValue(u.discount_max_pct === null || u.discount_max_pct === undefined ? "" : String(u.discount_max_pct));
                            }}
                          >
                            {u.discount_max_pct === null || u.discount_max_pct === undefined ? "Discount: no limit" : `Discount: ${Number(u.discount_max_pct)}%`}
                          </Button>
                        ) : null}
                        <Button
                          variant="ghost"
                          onClick={async () => {
                            const turningOff = Boolean(u.is_active);
                            const saved = await PUT<any>(`/users/${u.id}`, {
                              is_active: turningOff ? 0 : 1,
                              current_password: u.role === "superadmin" ? ownerPassword : "",
                            });
                            if (!saved?.success) {
                              const reason = saved?.error || "This account was not changed.";
                              setUserMsg(reason);
                              notifyError(reason);
                              return;
                            }
                            const changed = turningOff ? `${u.username} is disabled.` : `${u.username} is active again.`;
                            setUserMsg(changed);
                            notifySuccess(changed);
                            await qc.invalidateQueries({ queryKey: ["users"] });
                          }}
                        >
                          {u.is_active ? "Disable" : "Reactivate"}
                        </Button>
                      </div>
                    ) : null}
                  </td>
                </tr>
              );
            })}
          </Table>
          <div className="border-t border-border p-4">
            <input type="password" value={ownerPassword} onChange={(e) => setOwnerPassword(e.target.value)} placeholder="Your password, for Super Admin changes" className="h-11 w-full max-w-md rounded-lg border border-border bg-input px-3 text-sm text-text" />
          </div>
          {discountEdit ? (
            <div key={`disc-${discountEdit.id}`} className="border-t border-border p-4 space-y-2">
              <div className="text-sm font-semibold text-text">Discount limit for {discountEdit.public_name || discountEdit.username}</div>
              <p className="text-xs text-text2">The largest discount this person may give on one sale, as a percent of the sale. Leave it blank for no limit. Other people in the same role keep their own limit.</p>
              <div className="flex flex-wrap items-center gap-2">
                <input
                  aria-label="Discount limit percent"
                  inputMode="decimal"
                  value={discountValue}
                  onChange={(e) => setDiscountValue(e.target.value)}
                  placeholder="No limit"
                  className="h-10 w-32 rounded-lg border border-border bg-input px-3 text-sm text-text"
                />
                <span className="text-sm text-text2">%</span>
                <Button
                  onClick={async () => {
                    const raw = discountValue.trim().replace("%", "");
                    const saved = await PUT<any>(`/users/${discountEdit.id}`, { discount_max_pct: raw === "" ? null : raw });
                    if (!saved?.success) {
                      setUserMsg(saved?.error || "The discount limit was not saved.");
                      return;
                    }
                    setUserMsg(raw === "" ? `${discountEdit.username} has no discount limit.` : `${discountEdit.username} may give up to ${raw}% discount.`);
                    setDiscountEdit(null);
                    await qc.invalidateQueries({ queryKey: ["users"] });
                  }}
                >
                  Save limit
                </Button>
                <Button variant="ghost" onClick={() => setDiscountEdit(null)}>Cancel</Button>
              </div>
            </div>
          ) : null}
          {editing ? (
            <div key={editing.id} className="border-t border-border p-4 space-y-2">
              <div className="text-sm font-semibold text-text">Edit {editing.public_name || editing.username}</div>
              <div className="grid gap-2 sm:grid-cols-2">
                <input defaultValue={editing.first_name || ""} onChange={(e) => setEditing({ ...editing, first_name: e.target.value })} placeholder="First name" className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text" />
                <input defaultValue={editing.middle_name || ""} onChange={(e) => setEditing({ ...editing, middle_name: e.target.value })} placeholder="Middle name" className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text" />
                <input defaultValue={editing.surname || ""} onChange={(e) => setEditing({ ...editing, surname: e.target.value })} placeholder="Surname" className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text" />
                <select defaultValue={editing.name_format || "given_surname"} onChange={(e) => setEditing({ ...editing, name_format: e.target.value })} className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text">
                  <option value="given_surname">Display: First Surname</option>
                  <option value="surname_given">Display: Surname First</option>
                  <option value="given_middle_surname">Display: First Middle Surname</option>
                </select>
                <input defaultValue={editing.username || ""} onChange={(e) => setEditing({ ...editing, username: e.target.value })} placeholder="Username" className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text" />
                <input defaultValue={editing.email || ""} onChange={(e) => setEditing({ ...editing, email: e.target.value })} placeholder="Email" className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text" />
                <input defaultValue={editing.phone || ""} onChange={(e) => setEditing({ ...editing, phone: e.target.value })} placeholder="Phone" className="h-11 rounded-lg border border-border bg-input px-3 text-sm text-text" />
              </div>
              <div className="flex gap-2">
                <Button onClick={async () => {
                  const saved = await PUT<any>(`/users/${editing.id}`, {
                    first_name: editing.first_name,
                    middle_name: editing.middle_name,
                    surname: editing.surname,
                    username: editing.username,
                    email: editing.email,
                    phone: editing.phone,
                    name_format: editing.name_format || "given_surname",
                  });
                  if (!saved?.success) {
                    const reason = saved?.error || "The account was not saved.";
                    setUserMsg(reason);
                    notifyError(reason);
                    return;
                  }
                  setUserMsg("Account details saved.");
                  notifySuccess("Account details saved.");
                  setEditing(null);
                  await qc.invalidateQueries({ queryKey: ["users"] });
                }}>Save details</Button>
                <Button variant="secondary" onClick={() => setEditing(null)}>Close</Button>
              </div>
            </div>
          ) : null}
          {history ? (
            <div className="border-t border-border p-4 space-y-2">
              <div className="text-sm font-semibold text-text">
                History · {history.account?.public_name || "Account"}
              </div>
              {history.error ? <div className="text-sm text-err">{history.error}</div> : null}
              {(history.events || []).slice(0, 12).map((event: any) => (
                <div key={event.id} className="text-xs text-text2">
                  {(event.created_at || "").slice(0, 19)} · {event.actor_display_name || event.username || "Unknown"} · {event.role_at_event || ""} · {event.action}
                </div>
              ))}
              <Button variant="secondary" onClick={() => setHistory(null)}>Close</Button>
            </div>
          ) : null}
          {capabilities ? (
            <div className="border-t border-border p-4">
              <div className="mb-2 text-sm font-semibold text-text">
                Capabilities · {capabilities.public_name || capabilities.username}
              </div>
              <UserCapabilities account={capabilities} onClose={() => setCapabilities(null)} />
            </div>
          ) : null}
          </>
        )}
      </Card>
    </AppShell>
  );
}
