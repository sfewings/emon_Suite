// values: a grid of readings (DESIGN 6.2).
//
//   "values": [ {"feed": "Power board / Consumed", "label": "Consuming", "big": true,
//                "decimals": 0, "unit": "W", "domain": "solar",
//                "sub": "{derived/consumed/today|0} Wh today"} ],
//   "cols": 4
//
// "tint" colours the number as that reading is coloured on every boat screen ("sog", "twa",
// "rpm" and the rest: emon-ui.css, reading colours); it wins over "domain".
// "scale" multiplies the value for display, as 0.001 with "unit": "kWh" for a Wh feed.
// "unit" overrides the feed's own; "" hides it. "format": "time" shows a time in seconds
// since the epoch as "18:54" (today), "Yest 18:54" or "Mon 18:54", in place of decimals, the
// day small before the time so it fits a half-width column. "domain" colours the number
// with another domain's hue (Producing, on the Power tile). "sub" is a template line
// beneath.

(function () {
  "use strict";

  EmonUI.part("values", function (list, body, tile, ui) {
    var cols = Math.max(1, Math.min(4, tile.spec.cols || list.length || 1));
    var grid = ui.el("div", "kv c" + cols);
    var feeds = [];
    var cells = list.map(function (item) {
      var cell = ui.el("div");
      if (item.label) cell.appendChild(ui.el("div", "k", item.label));
      var v = ui.el("div", "v" + (item.big ? " big" : "") +
        (item.tint ? " r-" + item.tint : item.domain ? " t-" + item.domain : ""));
      var num = ui.el("span");
      var time = item.format === "time";
      // A time's day goes small in front ("Yest 19:01"); a unit small behind ("2874 W").
      var small = ui.el("small", time ? "pre" : "");
      if (time) v.appendChild(small);
      v.appendChild(num);
      if (!time) v.appendChild(small);
      cell.appendChild(v);
      var sub = null;
      if (item.sub) {
        var line = ui.el("div", "sub");
        cell.appendChild(line);
        // The sub line's numbers take the reading's colour, when it has one.
        sub = ui.templateInto(line, item.sub, item.tint ? "r-" + item.tint : item.domain ? "t-" + item.domain : "");
        feeds = feeds.concat(ui.templateFeeds(item.sub));
      }
      if (item.feed) feeds.push(item.feed);
      grid.appendChild(cell);
      return { item: item, num: num, small: small, sub: sub };
    });
    body.appendChild(grid);

    return {
      feeds: feeds,
      update: function (view) {
        cells.forEach(function (c) {
          var value = c.item.feed ? view.value(c.item.feed) : null;
          if (typeof value === "number" && typeof c.item.scale === "number") value = value * c.item.scale;
          var time = c.item.format === "time";
          if (time) {
            var t = ui.fmtTime(value);
            var at = t.lastIndexOf(" ");
            c.small.textContent = at === -1 ? "" : t.slice(0, at);
            c.num.textContent = t.slice(at + 1);
          } else {
            // An item with no feed of its own is a label and its "sub" line, no number.
            c.num.textContent = c.item.feed ? ui.fmt(value, c.item.decimals) : "";
            var u = c.item.unit !== undefined ? c.item.unit : (c.item.feed ? view.unit(c.item.feed) : "");
            c.small.textContent = value === null ? "" : u;
          }
          if (c.sub) c.sub(view);
        });
      }
    };
  });
}());
