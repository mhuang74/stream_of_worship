import { ChangelogPage, marketingChangelogMetadata } from "@/components/ChangelogPage";

export const metadata = marketingChangelogMetadata("zh-Hant");

export default function Page() {
  return <ChangelogPage locale="zh-Hant" />;
}
