import { redirect } from "next/navigation";
import { Suspense } from "react";
import { SystemHealthView } from "@/components/system-health-view";
import { collectSystemHealth } from "@/lib/system-health";
import { auth } from "../(auth)/auth";

async function HealthContent() {
  const session = await auth();
  if (!session?.user) {
    redirect("/login");
  }
  return <SystemHealthView services={await collectSystemHealth()} />;
}

export default function HealthPage() {
  return (
    <Suspense
      fallback={
        <main className="min-h-dvh bg-background px-5 py-8 text-foreground sm:px-8">
          <div className="mx-auto max-w-5xl text-sm text-muted-foreground">
            Checking service health...
          </div>
        </main>
      }
    >
      <HealthContent />
    </Suspense>
  );
}