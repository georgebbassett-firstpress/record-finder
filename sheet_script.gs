/**
 * First Press record finder -> Google Sheet.
 * Paste this into the sheet's Extensions > Apps Script, then Deploy > New deployment
 * > Web app (Execute as: Me, Who has access: Anyone). Put the web app URL in the
 * SHEET_WEBHOOK secret on GitHub.
 */
const FINDS = 'Finds';
const BY_SELLER = 'By seller';
const HEAD = ['Found', 'Seller', 'Rating', 'From', 'Record', 'Media', 'Sleeve', 'Price £',
              'Post £', 'Cost £', 'Discogs £', 'Below Discogs', 'Your shop £', 'Margin £',
              'Markup', 'Want list', 'Alert', 'Link', 'Listing id'];

function doPost(e) {
  const body = JSON.parse(e.postData.contents);
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sh = ss.getSheetByName(FINDS) || ss.insertSheet(FINDS);
  if (sh.getLastRow() === 0) {
    sh.appendRow(HEAD);
    sh.setFrozenRows(1);
    sh.getRange(1, 1, 1, HEAD.length).setFontWeight('bold');
  }
  const have = new Set(sh.getLastRow() > 1
    ? sh.getRange(2, HEAD.length, sh.getLastRow() - 1, 1).getValues().map(r => String(r[0])) : []);
  const rows = (body.finds || []).filter(f => !have.has(String(f.id))).map(f => [
    new Date(f.t * 1000), f.seller, f.rating + '%', f.region, f.title, f.media, f.sleeve,
    f.price, f.post, Math.round((f.price + f.post) * 100) / 100, f.market, f.discount,
    f.shop, f.margin, f.markup, f.want ? 'yes' : '', f.sent || 'digest',
    'https://www.discogs.com/sell/item/' + f.id, String(f.id)]);
  if (rows.length) {
    sh.getRange(sh.getLastRow() + 1, 1, rows.length, HEAD.length).setValues(rows);
    sh.getRange(2, 12, sh.getLastRow() - 1, 1).setNumberFormat('0%');
    sh.getRange(2, 15, sh.getLastRow() - 1, 1).setNumberFormat('0.0"×"');
  }
  rebuildBySeller(ss, sh);
  return ContentService.createTextOutput(JSON.stringify({ok: true, added: rows.length}));
}

/** One block per seller: shop link and totals, then their records best margin first. */
function rebuildBySeller(ss, finds) {
  const out = ss.getSheetByName(BY_SELLER) || ss.insertSheet(BY_SELLER);
  out.clear();
  if (finds.getLastRow() < 2) return;
  const cutoff = Date.now() - 30 * 86400 * 1000;
  const data = finds.getRange(2, 1, finds.getLastRow() - 1, HEAD.length).getValues()
    .filter(r => new Date(r[0]).getTime() > cutoff);
  const groups = {};
  data.forEach(r => (groups[r[1]] = groups[r[1]] || []).push(r));
  const sellers = Object.keys(groups).sort((a, b) =>
    groups[b].reduce((s, r) => s + r[13], 0) - groups[a].reduce((s, r) => s + r[13], 0));
  const rows = [], bold = [];
  sellers.forEach(s => {
    const g = groups[s].sort((a, b) => b[13] - a[13]);
    const cost = g.reduce((t, r) => t + r[9], 0), margin = g.reduce((t, r) => t + r[13], 0);
    bold.push(rows.length + 1);
    rows.push([s + '  (' + g[0][2] + ', ' + g[0][3] + ')', g.length + ' records',
               'Cost £' + cost.toFixed(2), 'Margin £' + margin.toFixed(0),
               '=HYPERLINK("https://www.discogs.com/seller/' + s + '/profile","Open shop")', '', '']);
    g.forEach(r => rows.push(['   ' + r[4], r[5] + '/' + r[6], r[9], r[10], r[12], r[13],
                             '=HYPERLINK("' + r[17] + '","Buy")']));
    rows.push(['', '', '', '', '', '', '']);
  });
  out.getRange(1, 1, 1, 7).setValues([['Seller / record', 'Grade', 'Cost £', 'Discogs £',
                                       'Your shop £', 'Margin £', 'Link']]).setFontWeight('bold');
  out.getRange(2, 1, rows.length, 7).setValues(rows);
  bold.forEach(i => out.getRange(i + 1, 1, 1, 7).setFontWeight('bold').setBackground('#f1efe8'));
  out.setFrozenRows(1);
  out.setColumnWidth(1, 420);
}
