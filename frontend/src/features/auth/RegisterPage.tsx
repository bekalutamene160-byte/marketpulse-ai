/**
 * Registration screen (blueprint FR-001, 14.1 /auth/register).
 *
 * One form creates the user AND their first organization (owner membership +
 * a General workspace on the server side). Password policy is enforced here and
 * re-validated by the server; duplicate email/slug surfaces as 409 CONFLICT.
 */

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { Link, useNavigate } from "react-router-dom";
import { z } from "zod";

import { Button, TextField } from "../../components/ui/Controls";
import { Card } from "../../components/ui/Feedback";
import { ApiError, authApi, isUnauthorized } from "../../lib/api";
import { explainInline } from "../../lib/explain";
import { motion } from "framer-motion";
import { AuroraBackground, TiltCard } from "../../components/ui/Wow";

const registerSchema = z.object({
  email: z.email({ message: "Enter a valid email address" }),
  password: z
    .string()
    .min(12, "Use at least 12 characters")
    .max(128, "Use at most 128 characters"),
  organization_name: z
    .string()
    .trim()
    .min(1, "Give your organization a name")
    .max(200, "Keep the name under 200 characters"),
});

type RegisterValues = z.infer<typeof registerSchema>;

export function RegisterPage() {
  const navigate = useNavigate();
  const [serverMessage, setServerMessage] = useState<string | null>(null);

  const {
    register: field,
    handleSubmit,
    formState: { errors, isSubmitting },
  } = useForm<RegisterValues>({ resolver: zodResolver(registerSchema) });

  const register = useMutation({
    mutationFn: (values: RegisterValues) => authApi.register(values),
    onSuccess: async () => {
      // Registration sets HttpOnly session cookies. Verify the session really
      // resolved before navigating: a privacy extension or a strict cookie
      // setting can silently drop Set-Cookie, and a plain navigate("/") would
      // then bounce the user to /login with no explanation (a real-world report).
      try {
        await authApi.me();
        void navigate("/", { replace: true });
      } catch (error) {
        if (isUnauthorized(error)) {
          void navigate("/login", {
            replace: true,
            state: {
              notice:
                "Your account was created, but this browser did not keep the sign-in session (a privacy extension or strict cookie setting can cause this). Please sign in below.",
            },
          });
        } else {
          // Network / 5xx: let the protected route show its honest error state.
          void navigate("/", { replace: true });
        }
      }
    },
    onError: (error: unknown) => {
      // v7: duplicate emails and rate limits get a plain-language next step
      // ("log in instead", "wait a minute") instead of a bare code+message.
      setServerMessage(
        error instanceof ApiError
          ? explainInline(error)
          : "Could not create the account. Please try again.",
      );
    },
  });

  return (
    <AuroraBackground>
    <main className="flex min-h-dvh items-center justify-center px-4 py-10">
      <motion.div
        initial={{ opacity: 0, y: 18, scale: 0.985 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        transition={{ duration: 0.55, ease: [0.22, 1, 0.36, 1] }}
        className="w-full max-w-md"
      >
      <TiltCard>
      <Card className="w-full shadow-glow">
        <div className="mb-4 flex items-center gap-3">
          <span
            aria-hidden="true"
            className="grid h-11 w-11 place-items-center rounded-xl bg-gradient-to-br from-gold-400 to-gold-600 text-lg font-black text-navy-950 shadow-glow"
          >
            M
          </span>
          <div>
            <p className="mp-gradient-text text-lg font-bold">MarketPulse AI</p>
            <p className="text-xs text-ink-400">Know the market. Anticipate the move.</p>
          </div>
        </div>
        <h1 className="text-xl font-semibold text-ink-50">Create your account</h1>
        <p className="mb-5 mt-1 text-sm text-ink-400">
          Already have one?{" "}
          <Link to="/login" className="text-gold-400 underline-offset-2 hover:underline">
            Sign in
          </Link>
        </p>

        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            void handleSubmit((values: RegisterValues) => {
              register.mutate(values);
            })(event);
          }}
          noValidate
        >
          <TextField
            id="register-organization"
            label="Organization name"
            autoComplete="organization"
            error={errors.organization_name?.message}
            {...field("organization_name")}
          />
          <TextField
            id="register-email"
            label="Work email"
            type="email"
            autoComplete="email"
            error={errors.email?.message}
            {...field("email")}
          />
          <TextField
            id="register-password"
            label="Password"
            type="password"
            autoComplete="new-password"
            error={errors.password?.message}
            {...field("password")}
          />
          <p className="text-xs text-ink-400">
            At least 12 characters. You will be the owner of your organization and can invite
            your team later.
          </p>

          {serverMessage !== null && (
            <p
              role="alert"
              className="rounded-md border border-status-error/40 px-3 py-2 text-sm text-status-error"
            >
              {serverMessage}
            </p>
          )}

          <Button type="submit" disabled={isSubmitting || register.isPending}>
            {register.isPending ? "Creating account…" : "Create account"}
          </Button>
        </form>
      </Card>
      </TiltCard>
      </motion.div>
    </main>
    </AuroraBackground>
  );
}
