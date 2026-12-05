/**
 * First Press record finder -> Google Sheet (v2: vibes column, full refresh).
 * Paste into the sheet's Extensions > Apps Script. To update an existing deployment
 * without changing its URL: Deploy > Manage deployments > pencil > Version: New version > Deploy.
 */
const VERSION = 2;
const FINDS = 'Finds';
const BY_SELLER = 'By seller';
const HEAD = ['Found', 'Seller', 'Rating', 'From', 'Record', 'Media', 'Sleeve', 'Price £',
              'Post £', 'Cost £', 'Discogs £', 'Below Discogs', 'Your shop £', 'Margin £',
              'Markup', 'Vibes', 'Want list', 'Alert', 'Link', 'Listing id'];
const C = Object.fromEntries(HEAD.map((h, i) => [h, i]));

function row(f) {
  return [new Date(f.t * 1000), f.seller, f.rating + '%', f.region === 'UK' ? 'UK' : (f.country || f.region),
          f.title, f.media, f.sleeve, f.price, f.post, Math.round((f.price + f.post) * 100) / 100,
          f.market, f.discount, f.shop, f.margin, f.markup, f.vibes == null ? '' : f.vibes,
          f.want ? 'yes' : '', f.sent || 'digest', 'https://www.discogs.com/sell/item/' + f.id, String(f.id)];
}

function doPost(e) {
  const body = JSON.parse(e.postData.contents);
  if (body.mode === 'probe') return ContentService.createTextOutput(JSON.stringify({ok: true, v: VERSION}));
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sh = ss.getSheetByName(FINDS) || ss.insertSheet(FINDS);
  if (body.mode === 'replace' || sh.getLastRow() === 0 || sh.getRange(1, 1, 1, sh.getLastColumn()).getValues()[0].indexOf('Vibes') < 0) {
    sh.clear();
    sh.getRange(1, 1, 1, HEAD.length).setValues([HEAD]).setFontWeight('bold');
    sh.setFrozenRows(1);
  }
  const have = new Set(sh.getLastRow() > 1
    ? sh.getRange(2, C['Listing id'] + 1, sh.getLastRow() - 1, 1).getValues().map(r => String(r[0])) : []);
  const rows = (body.finds || []).filter(f => !have.has(String(f.id))).map(row);
  if (rows.length) {
    sh.getRange(sh.getLastRow() + 1, 1, rows.length, HEAD.length).setValues(rows);
    const n = sh.getLastRow() - 1;
    sh.getRange(2, C['Below Discogs'] + 1, n, 1).setNumberFormat('0%');
    sh.getRange(2, C['Markup'] + 1, n, 1).setNumberFormat('0.0"×"');
    sh.getRange(2, C['Vibes'] + 1, n, 1).setNumberFormat('0.0');
  }
  if (body.rebuild !== false) rebuildBySeller(ss, sh);
  return ContentService.createTextOutput(JSON.stringify({ok: true, v: VERSION, added: rows.length}));
}

/** One block per seller: shop link and totals, then their records best margin first. */
function rebuildBySeller(ss, finds) {
  const out = ss.getSheetByName(BY_SELLER) || ss.insertSheet(BY_SELLER);
  out.clear();
  if (finds.getLastRow() < 2) return;
  const cutoff = Date.now() - 30 * 86400 * 1000;
  const data = finds.getRange(2, 1, finds.getLastRow() - 1, HEAD.length).getValues()
    .filter(r => new Date(r[C['Found']]).getTime() > cutoff);
  const groups = {};
  data.forEach(r => (groups[r[C['Seller']]] = groups[r[C['Seller']]] || []).push(r));
  const sum = (g, k) => g.reduce((t, r) => t + (Number(r[C[k]]) || 0), 0);
  const sellers = Object.keys(groups).sort((a, b) => sum(groups[b], 'Margin £') - sum(groups[a], 'Margin £'));
  const rows = [], bold = [];
  sellers.forEach(s => {
    const g = groups[s].sort((a, b) => b[C['Margin £']] - a[C['Margin £']]);
    const vib = g.filter(r => r[C['Vibes']] !== '');
    bold.push(rows.length + 1);
    rows.push([s + '  (' + g[0][C['Rating']] + ', ' + g[0][C['From']] + ')', g.length + ' records',
               'Cost £' + sum(g, 'Cost £').toFixed(2), 'Margin £' + sum(g, 'Margin £').toFixed(0), '',
               vib.length ? 'Avg vibes ' + (sum(vib, 'Vibes') / vib.length).toFixed(1) : '',
               '=HYPERLINK("https://www.discogs.com/seller/' + s + '/profile","Open shop")']);
    g.forEach(r => rows.push(['   ' + r[C['Record']], r[C['Media']] + '/' + r[C['Sleeve']], r[C['Cost £']],
                             r[C['Discogs £']], r[C['Your shop £']] + ' → £' + r[C['Margin £']],
                             r[C['Vibes']], '=HYPERLINK("' + r[C['Link']] + '","Buy")']));
    rows.push(['', '', '', '', '', '', '']);
  });
  out.getRange(1, 1, 1, 7).setValues([['Seller / record', 'Grade', 'Cost £', 'Discogs £',
                                       'Your shop £ → margin', 'Vibes', 'Link']]).setFontWeight('bold');
  out.getRange(2, 1, rows.length, 7).setValues(rows);
  bold.forEach(i => out.getRange(i + 1, 1, 1, 7).setFontWeight('bold').setBackground('#f1efe8'));
  out.setFrozenRows(1);
  out.setColumnWidth(1, 420);
}
