import { compare } from "bcrypt-ts";
import NextAuth, { type DefaultSession } from "next-auth";
import type { DefaultJWT } from "next-auth/jwt";
import Credentials from "next-auth/providers/credentials";
import { DUMMY_PASSWORD } from "@/lib/constants";
import { authConfig } from "./auth.config";

const AUTH_SERVICE_URL =
  process.env.AUTH_SERVICE_URL ?? "http://127.0.0.1:8002";

// Test-only dummy login (Playwright/e2e and local UI testing). Active ONLY
// when both env vars are set AND this is not a production build; in
// production these vars are ignored entirely and the real auth service is
// the only path. Credentials live in .env.local (E2E_AUTH_EMAIL /
// E2E_AUTH_PASSWORD) so they never land in the image or git.
const E2E_AUTH_EMAIL = process.env.E2E_AUTH_EMAIL?.trim().toLowerCase() ?? "";
const E2E_AUTH_PASSWORD = process.env.E2E_AUTH_PASSWORD ?? "";
const dummyLoginEnabled =
  process.env.NODE_ENV !== "production" &&
  E2E_AUTH_EMAIL.length > 0 &&
  E2E_AUTH_PASSWORD.length > 0;

export type UserType = "regular";

declare module "next-auth" {
  interface Session extends DefaultSession {
    user: {
      id: string;
      type: UserType;
    } & DefaultSession["user"];
  }

  interface User {
    email?: string | null;
    id?: string;
    type: UserType;
  }
}

declare module "next-auth/jwt" {
  interface JWT extends DefaultJWT {
    id: string;
    type: UserType;
  }
}

export const {
  handlers: { GET, POST },
  auth,
  signIn,
  signOut,
} = NextAuth({
  ...authConfig,
  callbacks: {
    jwt({ token, user }) {
      if (user) {
        token.id = user.id as string;
        token.type = user.type;
      }

      return token;
    },
    session({ session, token }) {
      if (session.user) {
        session.user.id = token.id;
        session.user.type = token.type;
      }

      return session;
    },
  },
  providers: [
    Credentials({
      async authorize(credentials) {
        const email = String(credentials.email ?? "")
          .trim()
          .toLowerCase();
        const password = String(credentials.password ?? "");

        // Test-only dummy login: checked BEFORE the real auth service so e2e
        // runs do not depend on it. Never active in production (see the
        // dummyLoginEnabled guard above).
        if (
          dummyLoginEnabled &&
          email === E2E_AUTH_EMAIL &&
          password === E2E_AUTH_PASSWORD
        ) {
          return {
            id: `e2e-${E2E_AUTH_EMAIL}`,
            email: E2E_AUTH_EMAIL,
            type: "regular" as const,
          };
        }

        try {
          const res = await fetch(
            `${AUTH_SERVICE_URL}/api/verify`,
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ email, password }),
            },
          );

          if (!res.ok) {
            // Equalize timing so unknown emails don't leak account existence.
            await compare(password, DUMMY_PASSWORD);
            return null;
          }

          const data = await res.json();
          return {
            id: data.id,
            email: data.email,
            type: "regular" as const,
          };
        } catch {
          // Service unavailable — fail closed.
          await compare(password, DUMMY_PASSWORD);
          return null;
        }
      },
      credentials: {
        email: { label: "Email", type: "email" },
        password: { label: "Password", type: "password" },
      },
    }),
  ],
});
