/* One marked example for each of the five tools, for the button "Try an example". Every name ends in "(example)" and
   every address is a ".example" one, so none of it can be taken for a real seller, store, order or notice. The tool's
   own page puts an example into its form and sends it through the same API as typed input; it is stored, listed and
   deleted like any other entry. Nothing here is loaded unless that button is pressed. */
(function () {
  "use strict";
  const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
  // a day counted back from today, so the example's return window is still open whenever it is tried
  function ago(days) { const t = new Date(); return new Date(t.getFullYear(), t.getMonth(), t.getDate() - days); }
  const written = (d) => MONTHS[d.getMonth()] + " " + d.getDate() + ", " + d.getFullYear();

  window.CounterExamples = {
    haggle: () => ({
      title: "Standing desk (example)", budget: "$400.00", quantity: "1", seller: "Northfield Office (example)",
      text: ["Northfield Office (example) <sales@northfield-office.example>", "Standing desk, oak top: $389.00", "Shipping: $35.00", "Sales tax: $31.12",
        "Total: $455.12", "New, in the box. Returns within 30 days."].join("\n"),
    }),
    fineprint: () => ({
      title: "Gym membership (example)",
      text: ["Riverbend Fitness (example) membership agreement. Questions: members@riverbend-fitness.example",
        "The monthly fee is $49.00. A one-time joining fee of $75.00 is charged on the first day.",
        "This agreement renews automatically for successive one-year terms unless you give written notice at least 60 days before the end of the term.",
        "If you cancel before the end of the term, an early termination fee of $150.00 applies.",
        "We may change the monthly fee with 30 days' notice.",
        "Any dispute is resolved by binding arbitration."].join("\n"),
    }),
    policybook: () => ({
      name: "Maple Street Lamps (example)", url: "https://maplestreetlamps.example/returns", channel: "both",
      text: ["Maple Street Lamps (example) return policy, in effect from November 1, 2026.",
        "Items may be returned within 30 days of delivery.", "A refund is sent back to the card you paid with.",
        "The buyer pays for return shipping.", "Final sale items cannot be returned."].join("\n"),
    }),
    returnby: () => ({
      text: ["Maple Street Lamps (example) <orders@maplestreetlamps.example>", "Order #M-2041", "Order date: " + written(ago(6)), "Delivered: " + written(ago(3)),
        "Desk lamp  1  $40.00", "Total $40.00"].join("\n"),
      r_store: "Maple Street Lamps (example)",
      r_text: "Items may be returned within 30 days of delivery.",
    }),
    recallcheck: () => ({
      label: { category: "consumer_product", brand: "Kettleworks (example)", product_name: "Electric kettle", model: "KW-17", lot: "L2231" },
      notice: { category: "consumer_product", number: "EXAMPLE-001", title: "Kettleworks (example) electric kettles recalled: the handle can come loose",
        brand: "Kettleworks (example)", product_name: "Electric kettle", models: "KW-17, KW-18",
        affected: "Lot codes L2200 through L2260 are affected.", remedy: "Stop using the kettle and ask Kettleworks (example) for a free replacement.",
        link: "https://kettleworks.example/recall" },
    }),
  };
})();
