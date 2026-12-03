import { ChangelogPage, marketingChangelogMetadata } from "@/components/ChangelogPage";

export const metadata = marketingChangelogMetadata("en");

export default function Page() {
  return <ChangelogPage locale="en" />;
}
