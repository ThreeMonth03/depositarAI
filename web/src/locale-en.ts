import type { Messages } from "./locale-zh-tw";

const seconds = new Intl.NumberFormat("en", {
  style: "unit",
  unit: "second",
  unitDisplay: "long",
});

const en: Messages = {
  siteDescription:
    "Explore depositar datasets by asking a question and following up.",
  cancel: "Cancel",
  accessChecking: "Checking access…",
  accessUnavailable: "We couldn’t check access. Please try again shortly.",
  accessRecheck: "Check again",
  verifying: "Verifying your browser…",
  verificationDraftUnavailable:
    "We couldn’t save your search. Please enter it again after verification.",
  verificationContinue: "Continue to verification",
  verificationConditionsUnchanged: "Your filters stayed the same. ",
  verificationInterrupted: "Verify your browser again to start a new search.",
  verificationFailed:
    "We couldn’t verify your browser. Enable cookies and JavaScript, then try again.",
  verificationRetry: "Verify again",
  siteNotice: "Site announcement",
  noticeScheduled: "Scheduled maintenance",
  noticeDegraded: "Reduced service",
  noticeDismiss: "Dismiss announcement",
  reconnectHint: "Checking the status of your search. Please wait.",
  busyHint: (delay, retry, attempts) =>
    `We’ll retry in about ${seconds.format(delay)} (attempt ${retry} of ${attempts}).`,
  progressReconnect: "Connection lost. Reconnecting…",
  progressBusy: "Search is busy",
  progressSearching: "Searching…",
  progressElapsed: (seconds) => `Elapsed time: ${seconds} s`,
  progressStop: "Stop waiting",
  retryLater: (delay) =>
    `Choose “Retry this search” in about ${seconds.format(delay)}.`,
  retryNow: "You can now choose “Retry this search”.",
  feedbackRetry: "We couldn’t send your feedback. Please try again.",
  feedbackHelpful: "Helpful",
  feedbackNotHelpful: "Not helpful",
  feedbackGroup: "Answer feedback",
  feedbackQuestion: "Were these results helpful?",
  feedbackThanks: "Thank you for your feedback",
  feedbackReportIrrelevant: "Report this result as irrelevant",
  feedbackReported: "Reported",
  feedbackIrrelevant: "Irrelevant",
  mapBox: "Map selection",
  mapBoxLongitudeRange:
    "West and east longitudes must be between −180° and 180°.",
  mapBoxLatitudeRange:
    "South and north latitudes must be between −90° and 90°.",
  mapBoxLongitudeOrder:
    "West longitude must be less than east longitude. The box must stay on one side of the antimeridian.",
  mapBoxLatitudeOrder: "South latitude must be less than north latitude.",
  mapBoxLongitudeSpan: (degrees) =>
    `West and east longitudes can differ by up to ${degrees}°.`,
  mapBoxLatitudeSpan: (degrees) =>
    `South and north latitudes can differ by up to ${degrees}°.`,
  mapNearby: (name) => `${name} and nearby areas`,
  regionNorth: "Northern Taiwan",
  regionCentral: "Central Taiwan",
  regionSouth: "Southern Taiwan",
  regionEast: "Eastern Taiwan",
  regionIslands: "Outlying islands",
  counties: {
    "09007": "Lienchiang County",
    "09020": "Kinmen County",
    "10002": "Yilan County",
    "10004": "Hsinchu County",
    "10005": "Miaoli County",
    "10007": "Changhua County",
    "10008": "Nantou County",
    "10009": "Yunlin County",
    "10010": "Chiayi County",
    "10013": "Pingtung County",
    "10014": "Taitung County",
    "10015": "Hualien County",
    "10016": "Penghu County",
    "10017": "Keelung City",
    "10018": "Hsinchu City",
    "10020": "Chiayi City",
    "63000": "Taipei City",
    "64000": "Kaohsiung City",
    "65000": "New Taipei City",
    "66000": "Taichung City",
    "67000": "Tainan City",
    "68000": "Taoyuan City",
  },
};

export default en;
