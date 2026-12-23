import Link from "next/link";
import { t } from "@/strings/ru";

export default function NotFound() {
  return (
    <div className="page">
      <h1>{t.errors.notFound}</h1>
      <p>
        <Link href="/">{t.errors.toOverview}</Link>
      </p>
    </div>
  );
}
