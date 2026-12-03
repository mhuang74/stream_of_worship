"use client";

import { canReviewLyrics } from "@/lib/lyrics/review-access";
import { useEffect } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { isProjectionRoute } from "@/lib/routes";
import { useLocale } from "@/hooks/useLocale";
import { useSignOut } from "@/hooks/useSignOut";
import { useSession } from "@/lib/auth-client";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Button, buttonVariants } from "@/components/ui/button";
import { LanguageSwitcher } from "@/components/layout/LanguageSwitcher";
import { GlueNotificationsBell } from "@/components/layout/GlueNotificationsBell";
import { LogOut, Settings, User, Home, Newspaper } from "lucide-react";
import { cn } from "@/lib/utils";
import { getMarketingUrl } from "@/lib/marketing-url";
import { cacheWorshipListDocument } from "@/lib/offline/document-cache";

export function Header({ enableGlueVersions = false }: { enableGlueVersions?: boolean }) {
  const pathname = usePathname();
  const router = useRouter();
  const { t, locale } = useLocale();
  const { signOutAndRedirect } = useSignOut();
  const { data: session } = useSession();
  const user = session?.user;

  // Opportunistic /worship document pre-cache (issue #211 follow-up): any
  // authed online page boot warms the worship list's document so the
  // redirect target works before any songset download has cached it.
  // Best-effort — a failure degrades to the SW's offline fallback page.
  useEffect(() => {
    if (!user || navigator.onLine === false) return;
    void cacheWorshipListDocument().catch(() => {});
  }, [user]);

  if (pathname?.startsWith("/share/") || isProjectionRoute(pathname)) {
    return null;
  }

  return (
    <header className="sticky top-0 z-50 w-full border-b border-border bg-background/95 backdrop-blur">
      <div className="flex h-14 items-center gap-4 px-4">
        {/* Mobile-only Home shortcut: the bottom nav drops Dashboard for
            Listen (issue #253), so Dashboard stays reachable from here. */}
        {user && (
          <Link
            href="/"
            aria-label={t("nav.dashboard")}
            className="lg:hidden text-muted-foreground hover:text-foreground transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded"
          >
            <Home className="size-5" />
          </Link>
        )}
        <Link href="/" className="flex items-center gap-2 font-semibold">
          <span className="text-primary">{t("brand.name")}</span>
        </Link>
        <nav className="hidden lg:flex items-center gap-6 ml-6" aria-label={t("nav.main.ariaLabel")}>
          {user ? (
            <>
              <Link
                href="/"
                className="text-sm font-medium text-muted-foreground hover:text-foreground transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded"
              >
                {t("nav.dashboard")}
              </Link>
              <Link
                href="/listen"
                className="text-sm font-medium text-muted-foreground hover:text-foreground transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded"
              >
                {t("nav.listen")}
              </Link>
              <Link
                href="/favorites"
                className="text-sm font-medium text-muted-foreground hover:text-foreground transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded"
              >
                {t("nav.favorites")}
              </Link>
              <Link
                href="/songsets"
                className="text-sm font-medium text-muted-foreground hover:text-foreground transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded"
              >
                {t("nav.songsets")}
              </Link>
              <Link
                href="/worship"
                className="text-sm font-medium text-muted-foreground hover:text-foreground transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded"
              >
                {t("nav.worship")}
              </Link>
            </>
          ) : (
            <>
              <Link
                href={`${getMarketingUrl(locale)}/about`}
                className="text-sm font-medium text-muted-foreground hover:text-foreground transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded"
              >
                {t("nav.about")}
              </Link>
            </>
          )}
        </nav>
        <div className="ml-auto flex items-center gap-2">
          {user ? (
            <>
              {enableGlueVersions && <GlueNotificationsBell />}
              <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="ghost" size="icon-sm" className="rounded-full size-8">
                  <Avatar className="size-8">
                    <AvatarFallback className="bg-primary text-primary-foreground text-xs font-semibold">
                      {user.name?.charAt(0).toUpperCase() ?? "?"}
                    </AvatarFallback>
                  </Avatar>
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-48">
                <DropdownMenuItem disabled className="text-xs text-muted-foreground">
                  <User className="size-4 mr-2" />
                  {user.name}
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                {canReviewLyrics(user) && (
                  <DropdownMenuItem onClick={() => router.push("/admin/lyrics-review")}>
                    <svg
                      xmlns="http://www.w3.org/2000/svg"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      className="size-4 mr-2"
                      aria-hidden="true"
                    >
                      <circle cx="10.5" cy="10.5" r="7.5" />
                      <path d="m16 16 5 5M10 13V6l4 2" />
                      <circle cx="8" cy="13" r="2" />
                    </svg>
                    {t("review.title")}
                  </DropdownMenuItem>
                )}
                <DropdownMenuItem onClick={() => router.push("/settings")}>
                  <Settings className="size-4 mr-2" />
                  {t("nav.settings")}
                </DropdownMenuItem>
                <DropdownMenuItem onClick={() => router.push("/changelog")}>
                  <Newspaper className="size-4 mr-2" />
                  {t("nav.changelog")}
                </DropdownMenuItem>
                <DropdownMenuItem onClick={signOutAndRedirect}>
                  <LogOut className="size-4 mr-2" />
                  {t("nav.signOut")}
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
            </>
          ) : (
            <>
              <Link
                href="/login"
                className={buttonVariants({ variant: "outline", size: "sm" })}
              >
                {t("auth.signIn.submit")}
              </Link>
              <Link href="/register" className={cn(buttonVariants({ size: "sm" }))}>
                {t("auth.register.submit")}
              </Link>
              <div className="hidden lg:flex ml-2 items-center">
                <LanguageSwitcher />
              </div>
            </>
          )}
        </div>
      </div>
    </header>
  );
}
