// Session 142 lane fa-ui handoff patch HP-1: the topic-switch notice's message carries the direction of its language.
// The message is server text (km.conversation.notice.TOPIC_SWITCH_MESSAGES); with the fa row of OI-860 a Farsi
// conversation shows Persian text here, which needs dir=rtl on the sentence while the English buttons stay as they are.
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { LanguageDirections, directionMap } from "../../components/bidi";
import type { TurnNotice } from "../../api/types";
import { TopicSwitchNotice } from "./TopicSwitchNotice";

afterEach(cleanup);

const dirs = directionMap([
  { code: "fa", direction: "rtl" },
  { code: "en", direction: "ltr" },
]);

const FA: TurnNotice = {
  kind: "topic_switch",
  message:
    "به نظر می\u200cرسد این موضوع جدیدی است. برای بیشترین دقت، گفت\u200cوگوی جدیدی آغاز کنید؛ ادامه دادن در همین گفت\u200cوگو دقت پاسخ\u200cها را کاهش خواهد داد.",
  language: "fa",
};
const EN: TurnNotice = {
  kind: "topic_switch",
  message: "This looks like a new topic. Start a new chat for the best accuracy.",
  language: "en",
};

const show = (notice: TurnNotice, provided = true) =>
  render(
    provided ? (
      <LanguageDirections.Provider value={dirs}>
        <TopicSwitchNotice notice={notice} choice={{ onNewChat: () => {}, onContinue: () => {} }} />
      </LanguageDirections.Provider>
    ) : (
      <TopicSwitchNotice notice={notice} choice={{ onNewChat: () => {}, onContinue: () => {} }} />
    ),
  );

describe("TopicSwitchNotice direction", () => {
  it("a Farsi notice: the message is dir=rtl inside a lang=fa banner; the buttons are outside the rtl sentence", () => {
    show(FA);
    const banner = screen.getByRole("note", { name: "New topic" });
    expect(banner.getAttribute("lang")).toBe("fa");
    const message = screen.getByText(FA.message);
    expect(message.tagName).toBe("P");
    expect(message.getAttribute("dir")).toBe("rtl");
    // the banner itself keeps the page direction: its chrome (icon, English buttons) is not mirrored
    expect(banner.getAttribute("dir")).toBeNull();
    const start = screen.getByRole("button", { name: "Start a new chat" });
    expect(message.contains(start)).toBe(false);
    expect(start.closest("[dir]")).toBeNull();
  });

  it("an English notice is dir=ltr", () => {
    show(EN);
    expect(screen.getByText(EN.message).getAttribute("dir")).toBe("ltr");
  });

  it("without the language list every message is dir=auto (the browser reads the first strong character)", () => {
    show(FA, false);
    expect(screen.getByText(FA.message).getAttribute("dir")).toBe("auto");
  });

  it("a notice without a language is dir=auto", () => {
    show({ ...FA, language: "" });
    expect(screen.getByText(FA.message).getAttribute("dir")).toBe("auto");
  });
});
