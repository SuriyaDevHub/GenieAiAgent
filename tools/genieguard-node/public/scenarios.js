// The demo scenarios – shared by the fake bot (bot.js, Node) and the flow page (browser replay).
// Each log step is [level, message]; RAW = a stack-trace line; a number = exit code; "HANG" / "CRASH" = how it ends.
export const START = (bot, task) => [
  ["INFO", `${bot} Bot triggered`], ["INFO", "Version : 4.2.1"], ["INFO", `Task : ${task}`],
  ["INFO", "Logging in to ICON"], ["INFO", "ICON login successful"],
];

export const SCENARIOS = {
  clean: { label: "Clean run", hint: "Runs fine – GenieGuard uploads nothing.",
    steps: [["INFO", "Opening input file Bond_Input.xlsx"], ["INFO", "Processing 3 rows"],
      ["INFO", "Creating ICON record for ISIN=XS0000000001"], ["INFO", "Creating ICON record for ISIN=XS0000000002"],
      ["INFO", "Creating ICON record for ISIN=XS0000000003"], ["INFO", "Bot Run Completed"], 0] },
  locked: { label: "Input file open in Excel", hint: "User-side problem: a rule answers in seconds, the user fixes it and reruns.",
    steps: [["INFO", "Opening input file Bond_Input.xlsx"],
      ["ERROR", "System.IO.IOException: The process cannot access the file 'Bond_Input.xlsx' because it is being used by another process."],
      ["RAW", "   at Genie.IM.BondSetup.InputReader.Open(String path) in InputReader.cs:line 42"],
      ["RAW", "   at Genie.IM.BondSetup.Runner.Run() in Runner.cs:line 118"], 1] },
  api503: { label: "Pricing API down", hint: "System outage: not the user's fault, not a bot bug – one ticket for everyone.",
    steps: [["INFO", "Opening input file Bond_Input.xlsx"], ["INFO", "Processing 3 rows"], ["INFO", "Fetching prices from Pricing API"],
      ["ERROR", "System.Net.WebException: The remote server returned an error: (503) Server Unavailable. Pricing API"],
      ["RAW", "   at Genie.IM.BondSetup.PricingClient.GetPrice(String isin) in PricingClient.cs:line 77"], 1] },
  partial: { label: "Partial success", hint: "The bot finishes (exit 0) but one item failed – still reported.",
    steps: [["INFO", "Opening input file Bond_Input.xlsx"], ["WARNING] [DATA", "Duplicate ISINs present in input: 1"],
      ["INFO", "Creating ICON record for ISIN=XS0000000001"],
      ["ERROR", "ICON rejected the record for ISIN=XS0000000002: duplicate key"],
      ["INFO", "Creating ICON record for ISIN=XS0000000003"], ["INFO", "Bot Run Partially Completed"], 0] },
  defect: { label: "Bot defect", hint: "A code bug: the user raises a ticket, L2 fixes it, GenieGuard tells the user 'fix ready'.",
    steps: [["INFO", "Opening input file Bond_Input.xlsx"], ["INFO", "Processing 3 rows"], ["INFO", "Saving to ICON"],
      ["ERROR", "System.NullReferenceException: Object reference not set to an instance of an object."],
      ["RAW", "   at Genie.IM.BondSetup.IconWriter.Save(BondRow row) in IconWriter.cs:line 204"], 1] },
  hang: { label: "Bot hangs (frozen window)", hint: "The case nobody sees today: the bot never ends, so it never uploads its log.",
    steps: [["INFO", "Opening input file Bond_Input.xlsx"], ["INFO", "Processing 3 rows"],
      ["INFO", "Waiting for the ICON confirmation window"], "HANG"] },
  crash: { label: "Bot crashes", hint: "The process disappears with no error line.",
    steps: [["INFO", "Opening input file Bond_Input.xlsx"], ["INFO", "Processing 3 rows"], ["INFO", "Saving to ICON"], "CRASH"] },
};
