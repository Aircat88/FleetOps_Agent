import type { OutboundMedia, UIMediaAttachment } from "@/lib/types";

/** A composer attachment before FleetOps stages it with the Gateway. */
export interface SendAttachment {
  media: OutboundMedia;
  preview: UIMediaAttachment;
}

/** Presentation-only options passed from the generic composer to FleetOps. */
export interface ComposerSendOptions {
  selectedSkillIds?: string[];
  sideChannel?: boolean;
  finalizeActiveTurn?: boolean;
}
