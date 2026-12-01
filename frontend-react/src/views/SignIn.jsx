import React, { useState, useEffect } from "react";
import {
  ShieldCheck,
  ChevronDown,
  HeartPulse,
  Stethoscope,
  ScrollText,
} from "lucide-react";
import { T, DEMO_STAFF, ROLE_META } from "../theme.js";
import { Card, Btn, Eyebrow, HseTile } from "../atoms.jsx";

const ICONS = {
  HeartPulse,
  Stethoscope,
  ShieldCheck,
  ScrollText,
};
const ROLE_ORDER = ["triage_nurse", "ed_doctor", "security_admin", "governance_auditor"];

export default function SignIn({ session, onSignIn }) {
  const demo = !!session?.demo_role_switcher_available;
  const optionsByRole = new Map((session?.all_role_options || []).map((option) => [option.role, option]));
  const options = ROLE_ORDER.map((role) => optionsByRole.get(role)).filter(Boolean);

  const [role, setRole] = useState(
    options[0]?.role || "triage_nurse",
  );

  const [person, setPerson] = useState(
    (
      DEMO_STAFF[options[0]?.role] || [
        { name: "Local user", grade: "" },
      ]
    )[0],
  );


  useEffect(() => {
    setPerson(
      (
        DEMO_STAFF[role] || [
          { name: "Local user", grade: "" },
        ]
      )[0],
    );
  }, [role]);

  return (
    <div
      style={{
        minHeight: "100vh",
        background: `linear-gradient(180deg, ${T.green50} 0%, ${T.canvas} 42%)`,
        fontFamily: T.font,
        color: T.ink,
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        padding: "48px 16px",
        boxSizing: "border-box",
      }}
    >
      <div
        className="fade-up"
        style={{
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          gap: 10,
          marginBottom: 26,
        }}
      >
        <HseTile size={56} />

        <div style={{ textAlign: "center" }}>
          <div
            style={{
              fontSize: 24,
              fontWeight: 700,
              letterSpacing: "-0.01em",
            }}
          >
            ALTER — Emergency Department Triage
          </div>

          <div
            style={{
              fontSize: 13.5,
              color: T.slate,
              marginTop: 3,
            }}
          >
            University Hospital Limerick · HSE Mid West
          </div>
        </div>
      </div>

      <Card
        className="fade-up"
        style={{
          width: "100%",
          maxWidth: 598,
          boxSizing: "border-box",
          padding: "clamp(16px, 5vw, 28px)",
        }}
      >
        {!demo ? (
          <>
            <div
              style={{
                fontSize: 19,
                fontWeight: 700,
              }}
            >
              Continue
            </div>

            <div
              style={{
                fontSize: 13.5,
                color: T.slate,
                marginTop: 4,
                marginBottom: 18,
                lineHeight: 1.5,
              }}
            >
              {session?.authenticated ? (
                <>
                  Signed in through your organisation as{" "}
                  <b>
                    {session.display_name || session.user_id}
                  </b>{" "}
                  (
                  {(session.display_roles || []).join(", ") ||
                    "no role assigned"}
                  ).
                </>
              ) : (
                <>
                  This deployment uses organisation sign-in.
                  Authenticate through your identity provider to
                  continue; the role selector is disabled here (
                  {session?.demo_role_switcher_reason ||
                    "by configuration"}
                  ).
                </>
              )}
            </div>

            <Btn
              onClick={() => onSignIn(null, null)}
              disabled={!session?.authenticated || !session.roles?.length}
              style={{
                width: "100%",
                padding: "12px",
                fontSize: 14.5,
              }}
            >
              Enter workspace
            </Btn>
          </>
        ) : (
          <>
            <div
              style={{
                fontSize: 19,
                fontWeight: 700,
                marginBottom: 18,
              }}
            >
              Open workspace
            </div>

            <Eyebrow style={{ marginBottom: 8 }}>
              Account role
            </Eyebrow>

            <div
              role="group"
              aria-label="Account role"
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(2, minmax(0, 1fr))",
                gap: 10,
                marginBottom: 16,
              }}
            >
              {options.map(({ role: roleKey, label }) => {
                const Icon =
                  ICONS[ROLE_META[roleKey]?.icon] ||
                  ShieldCheck;

                const active = role === roleKey;

                return (
                  <button
                    key={roleKey}
                      type="button"
                      aria-pressed={active}
                    onClick={() => setRole(roleKey)}
                    className="clickable"
                    title={
                      ROLE_META[roleKey]?.blurb || label
                    }
                    style={{
                      fontFamily: T.font,
                      display: "flex",
                      flexDirection: "column",
                      alignItems: "center",
                        gap: 8,
                        minHeight: 92,
                        padding: "14px 8px",
                      borderRadius: 10,
                      border: `1.5px solid ${
                        active ? T.green700 : T.border
                      }`,
                      background: active
                        ? T.green50
                        : T.surface,
                      color: active
                        ? T.green900
                        : T.slate,
                        fontSize: 13.5,
                      fontWeight: 600,
                      cursor: "pointer",
                      lineHeight: 1.25,
                    }}
                  >
                      <Icon size={21} strokeWidth={2} aria-hidden="true" />
                    {label}
                  </button>
                );
              })}
            </div>

            <Eyebrow style={{ marginBottom: 8 }}>
              Staff member
            </Eyebrow>

            <div
              style={{
                position: "relative",
                marginBottom: 14,
              }}
            >
              <select
                aria-label="Staff member"
                value={person.name}
                onChange={(event) =>
                  setPerson(
                    (DEMO_STAFF[role] || []).find(
                      (staffMember) =>
                        staffMember.name ===
                        event.target.value,
                    ) || person,
                  )
                }
                style={{
                  width: "100%",
                  appearance: "none",
                  fontFamily: T.font,
                  fontSize: 14,
                  padding: "11px 38px 11px 12px",
                  borderRadius: 9,
                  border: `1px solid ${T.border}`,
                  background: T.surface,
                  color: T.ink,
                }}
              >
                {(DEMO_STAFF[role] || []).map(
                  (staffMember) => (
                    <option
                      key={staffMember.name}
                      value={staffMember.name}
                    >
                      {staffMember.name}
                      {staffMember.grade
                        ? ` — ${staffMember.grade}`
                        : ""}
                    </option>
                  ),
                )}
              </select>

              <ChevronDown
                size={15}
                style={{
                  position: "absolute",
                  right: 12,
                  top: 13,
                  color: T.grey500,
                  pointerEvents: "none",
                }}
              />
            </div>

            <p style={{ fontSize: 12.5, color: T.slate }}>Local role selection · staff identity is not verified.</p>
            <Btn
              disabled={!options.some(option => option.role === role)}
              onClick={() =>
                onSignIn(role, person.name)
              }
              style={{
                width: "100%",
                padding: "12px",
                fontSize: 14.5,
              }}
            >
              Open workspace
            </Btn>
          </>
        )}

        <div
          style={{
            display: "flex",
            gap: 9,
            alignItems: "flex-start",
            marginTop: 18,
            color: T.slate,
            fontSize: 12.5,
            lineHeight: 1.45,
          }}
        >
          <ShieldCheck
            size={15}
            style={{
              marginTop: 1,
              flexShrink: 0,
              color: T.green500,
            }}
          />

          Access is role-based and enforced by the backend on
          every request. You will only see the queues, analytics
          and actions permitted for your role.
        </div>
      </Card>

      <div
        style={{
          marginTop: 18,
          fontSize: 12,
          color: T.grey500,
          textAlign: "center",
        }}
      >
        Authorised use only
      </div>
    </div>
  );
}
