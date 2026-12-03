import { ArrowRight } from "lucide-react";
import { t, type Locale } from "@/messages";
import { ArrangementPlayback } from "./ArrangementPlayback";
import styles from "./ArrangementDemo.module.css";

// Verified against Friday Worship - Arranged (2ZV5SHjAzw7ceJE-nREs2).
// The outgoing arrangement ends with two copies of section 3. The incoming
// recording opens with 35.9 seconds before verse 1, and its saved arrangement
// starts at section 2 (pre-chorus, 122.76 seconds).
const OUTGOING_TITLE = "我揚聲敬拜";
const INCOMING_TITLE = "祢的救恩";

export function ArrangementDemo({ locale }: { locale: Locale }) {
  const cut = t(locale, "home.arrangementDemo.cut");
  const bridge = t(locale, "home.arrangementDemo.bridge");
  const preChorus = t(locale, "home.arrangementDemo.preChorus");

  return (
    <ArrangementPlayback
      title={t(locale, "home.arrangementDemo.original")}
      caption={t(locale, "home.arrangementDemo.caption")}
      play={t(locale, "home.arrangementDemo.play")}
      playing={t(locale, "home.arrangementDemo.playing")}
      replay={t(locale, "home.arrangementDemo.replay")}
    >
      <div className={styles.source}>
        <div className={styles.sourceRow}>
          <p className={styles.song} lang="zh-Hant">{OUTGOING_TITLE}</p>
          <div className={styles.sections}>
            <span className={styles.section}>{bridge}</span>
            <del className={styles.cut}>
              <span className="sr-only">{cut}{" "}</span>
              <span className={styles.section}>{t(locale, "home.arrangementDemo.laterBridges")}</span>
              <span className={styles.section}>{t(locale, "home.arrangementDemo.choruses")}</span>
            </del>
          </div>
        </div>
        <div className={styles.sourceRow}>
          <p className={styles.song} lang="zh-Hant">{INCOMING_TITLE}</p>
          <div className={styles.sections}>
            <del className={`${styles.cut} ${styles.openingCut}`}>
              <span className="sr-only">{cut}{" "}</span>
              <span className={styles.section}>{t(locale, "home.arrangementDemo.opening")}</span>
              <span className={styles.section}>{t(locale, "home.arrangementDemo.verse1")}</span>
              <span className={styles.section}>{t(locale, "home.arrangementDemo.verse2")}</span>
            </del>
            <span className={`${styles.section} ${styles.incoming}`}>{preChorus}</span>
          </div>
        </div>
      </div>
      <div className={styles.arranged}>
        <p className={styles.label}>{t(locale, "home.arrangementDemo.arranged")}</p>
        <div className={styles.handoff}>
          <div>
            <p className={styles.song} lang="zh-Hant">{OUTGOING_TITLE}</p>
            <div className={styles.sections}>
              <span className={styles.section}>{bridge}</span>
              <span className={`${styles.section} ${styles.repeat}`}>
                {t(locale, "home.arrangementDemo.repeatedBridge")}
              </span>
            </div>
          </div>
          <ArrowRight aria-hidden="true" className={styles.arrow} />
          <div>
            <p className={styles.song} lang="zh-Hant">{INCOMING_TITLE}</p>
            <span className={`${styles.section} ${styles.incoming} ${styles.entry}`}>{preChorus}</span>
          </div>
        </div>
      </div>
    </ArrangementPlayback>
  );
}
