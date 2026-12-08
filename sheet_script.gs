/**
 * First Press record finder -> Google Sheet (v4: By seller rows hide with the controls, Sellers overview).
 * Paste into the sheet's Extensions > Apps Script. To update an existing deployment
 * without changing its URL: Deploy > Manage deployments > pencil > Version: New version > Deploy.
 */
const VERSION = 4;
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
  if (body.mode === 'tabs') {  // whole tabs built by the finder (e.g. Sellers summary)
    Object.keys(body.tabs || {}).forEach(name => writeTab(ss, name, body.tabs[name], body.formats || {}));
    return ContentService.createTextOutput(JSON.stringify({ok: true, v: VERSION}));
  }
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
  if (body.rebuild !== false) { rebuildBySeller(ss, sh); ensureSellersTab(ss); }
  return ContentService.createTextOutput(JSON.stringify({ok: true, v: VERSION, added: rows.length}));
}

/** One block per seller, with George's filter controls (K:L) kept between runs.
 *  Column H "Show" is TRUE when a row passes the controls; I "Dealer" names the seller
 *  on every row; seller header rows total only the rows that pass. */
const CONTROLS = [['Filter Controls', ''], ['Max Cost £', ''], ['Max Discogs £', ''], ['Grade', 'All'],
                  ['Format', 'All'], ['Min Cost £', ''], ['Min vibes', '']];

function showFormula(r) {
  return `=OR(A${r}="", G${r}="Open shop", AND(` +
    `IF($L$2="", TRUE, C${r}<=$L$2), IF($L$3="", TRUE, D${r}<=$L$3), ` +
    `IF(OR($L$4="", $L$4="All"), TRUE, B${r}=$L$4), ` +
    `IF(OR($L$5="", $L$5="All"), TRUE, REGEXMATCH(A${r}, "[(, ]([0-9]+x)?" & $L$5 & "[ ,)]")), ` +
    `IF($L$6="", TRUE, C${r}>=$L$6), IF($L$7="", TRUE, N(F${r})>=$L$7)))`;
}

function rebuildBySeller(ss, finds) {
  const out = ss.getSheetByName(BY_SELLER) || ss.insertSheet(BY_SELLER);
  // Controls: add any missing labels, never touch the values George has set.
  const ctl = out.getRange(1, 11, CONTROLS.length, 2).getValues();
  CONTROLS.forEach((c, i) => {
    if (!ctl[i][0]) out.getRange(i + 1, 11).setValue(c[0]);
    if (!ctl[i][0] && c[1] !== '') out.getRange(i + 1, 12).setValue(c[1]);
  });
  out.getRange(1, 11, 1, 2).setFontWeight('bold');
  out.getRange(1, 1, out.getMaxRows(), 9).clear();
  if (finds.getLastRow() < 2) return;
  const cutoff = Date.now() - 30 * 86400 * 1000;
  const data = finds.getRange(2, 1, finds.getLastRow() - 1, HEAD.length).getValues()
    .filter(r => new Date(r[C['Found']]).getTime() > cutoff);
  const groups = {};
  data.forEach(r => (groups[r[C['Seller']]] = groups[r[C['Seller']]] || []).push(r));
  const sum = (g, k) => g.reduce((t, r) => t + (Number(r[C[k]]) || 0), 0);
  const sellers = Object.keys(groups).sort((a, b) => sum(groups[b], 'Margin £') - sum(groups[a], 'Margin £'));
  const rows = [], bold = [];
  // Rows 2-8 stay clear (always shown) so the controls in K:L never get hidden.
  for (let i = 2; i <= CONTROLS.length + 1; i++) {
    rows.push([i === 2 ? 'Set the filter controls on the right (columns K–L); rows that don\'t match are hidden.' : '',
               '', '', '', '', '', '', '=TRUE', '']);
  }
  let r = CONTROLS.length + 2;  // sheet row being written
  sellers.forEach(s => {
    const g = groups[s].sort((a, b) => b[C['Margin £']] - a[C['Margin £']]);
    const top = r, first = r + 1, last = r + g.length;
    const rng = col => `${col}${first}:${col}${last}`;
    bold.push(top);
    const rating = (Number(g[0][C['Rating']]) * 100).toFixed(1) + '%';
    rows.push([`${s}  (${rating}, ${g[0][C['From']]})`,
      `=COUNTIFS(${rng('H')}, TRUE) & IF(COUNTIFS(${rng('H')}, TRUE)=1, " record", " records")`,
      `="Cost £" & TEXT(SUMIFS(${rng('C')}, ${rng('H')}, TRUE), "0.00")`,
      `="Margin £" & TEXT(SUM(ARRAYFORMULA(IF(${rng('H')}=TRUE, IFERROR(VALUE(REGEXEXTRACT(TO_TEXT(${rng('E')}), "→ £(-?[0-9.]+)")), 0), 0))), "0")`,
      '',
      `="Avg vibes " & IFERROR(TEXT(AVERAGEIFS(${rng('F')}, ${rng('H')}, TRUE), "0.0"), "-")`,
      `=HYPERLINK("https://www.discogs.com/seller/${s}/profile","Open shop")`,
      `=COUNTIFS(${rng('H')}, TRUE)>0`, `=IF(G${top}="Open shop", IFERROR(TRIM(LEFT(A${top}, FIND("(", A${top})-1)), TRIM(A${top})), "")`]);
    r++;
    g.forEach(x => {
      rows.push(['   ' + x[C['Record']], x[C['Media']] + '/' + x[C['Sleeve']], x[C['Cost £']], x[C['Discogs £']],
                 x[C['Your shop £']] + ' → £' + x[C['Margin £']], x[C['Vibes']],
                 `=HYPERLINK("${x[C['Link']]}","Buy")`, showFormula(r), `=IF(A${r}="", "", I${r - 1})`]);
      r++;
    });
    rows.push(['', '', '', '', '', '', '', `=H${top}`, '']);
    r++;
  });
  out.getRange(1, 1, 1, 9).setValues([['Seller / record', 'Grade', 'Cost £', 'Discogs £',
    'Your shop £ → margin', 'Vibes', 'Link', 'Show', 'Dealer']]).setFontWeight('bold');
  out.getRange(2, 1, rows.length, 9).setValues(rows);
  bold.forEach(i => out.getRange(i, 1, 1, 7).setFontWeight('bold').setBackground('#f1efe8'));
  out.getRange(2, 1).setFontStyle('italic');
  out.setFrozenRows(1);
  out.setColumnWidth(1, 420);
  out.hideColumns(9);
  applyShowFilter(out);
}

/** Hide By seller rows whose Show (column H) is FALSE. */
function applyShowFilter(sh) {
  SpreadsheetApp.flush();  // let the Show formulas recalculate first
  let f = sh.getFilter();
  if (f) f.remove();
  if (sh.getLastRow() < 2) return;
  f = sh.getRange(1, 1, sh.getLastRow(), 9).createFilter();
  f.setColumnFilterCriteria(8, SpreadsheetApp.newFilterCriteria().setHiddenValues(['FALSE']).build());
}

/** Runs by itself when George edits the sheet: changing a control re-hides rows. */
function onEdit(e) {
  const sh = e.range.getSheet();
  if (sh.getName() === BY_SELLER && e.range.getColumn() >= 11 && e.range.getRow() <= CONTROLS.length) {
    applyShowFilter(sh);
  }
}

/** "Sellers" tab: one row per seller, all live formulas on the Finds tab, so the
 *  yellow boxes re-filter it instantly. Rebuilt only when its layout changes;
 *  the values in the yellow boxes are kept. */
const SELLERS_LAYOUT = 'sellers-v2';

function ensureSellersTab(ss) {
  let sh = ss.getSheetByName('Sellers');
  if (sh && sh.getRange('A1').getNote() === SELLERS_LAYOUT) return;
  let keep = [[5], [15], [''], ['All'], [10]];
  if (sh) { keep = sh.getRange('B2:B6').getValues(); ss.deleteSheet(sh); }
  sh = ss.insertSheet('Sellers', 0);
  sh.getRange('A1').setValue('Sellers to concentrate on. Change the yellow boxes to re-filter; most records first.')
    .setFontWeight('bold').setNote(SELLERS_LAYOUT);
  sh.getRange(2, 1, 5, 1).setValues([['Min price £'], ['Max price £'], ['Min vibes'],
                                     ['Format (All, LP, 12", 7")'], ['Min records']]);
  sh.getRange(2, 2, 5, 1).setValues(keep).setBackground('#fff3b0');
  sh.getRange('B5').setDataValidation(SpreadsheetApp.newDataValidation()
    .requireValueInList(['All', 'LP', '12"', '7"'], true).build());
  const inner = `"select B, C, D, count(H), sum(H), max(I), avg(L), avg(P), sum(M) where H >= "&B2&" and H <= "&B3` +
    `&IF(B4="", "", " and P >= "&B4)&IF(OR(B5="", B5="All"), "", " and E contains '"&B5&"'")` +
    `&" group by B, C, D label B 'Seller', C 'Rating', D 'From', count(H) 'Records', sum(H) 'Records £', ` +
    `max(I) 'Postage £ (1 parcel)', avg(L) 'Avg below Discogs', avg(P) 'Avg vibes', sum(M) 'Your shop value £'"`;
  sh.getRange('A8').setFormula(`=IFERROR(QUERY(QUERY(Finds!A1:T, ${inner}, 1), "select * where Col4 >= "&B6&" order by Col4 desc", 1), "No sellers match these boxes")`);
  sh.getRange('J8:L8').setValues([['Total cost £', 'Margin £', 'Shop']]);
  sh.getRange('J9').setFormula('=ARRAYFORMULA(IF(A9:A="", "", E9:E + F9:F))');
  sh.getRange('K9').setFormula('=ARRAYFORMULA(IF(A9:A="", "", I9:I - J9:J))');
  sh.getRange('L9').setFormula('=ARRAYFORMULA(IF(A9:A="", "", HYPERLINK("https://www.discogs.com/seller/"&A9:A&"/profile", "Open shop")))');
  sh.getRange('A8:L8').setFontWeight('bold').setBackground('#f1efe8');
  sh.getRange('B9:B').setNumberFormat('0.0%');
  sh.getRange('G9:G').setNumberFormat('0%');
  sh.getRange('H9:H').setNumberFormat('0.0');
  sh.getRange('E9:F').setNumberFormat('£0.00');
  sh.getRange('I9:K').setNumberFormat('£0.00');
  sh.setFrozenRows(8);
  sh.setColumnWidth(1, 220);
}

/** Replace a tab with rows (first row = headings). Cells starting with = are formulas. */
function writeTab(ss, name, rows, formats) {
  const sh = ss.getSheetByName(name) || ss.insertSheet(name, 0);
  sh.clear();
  if (!rows || !rows.length) return;
  const width = Math.max(...rows.map(r => r.length));
  const grid = rows.map(r => r.concat(Array(width - r.length).fill('')));
  sh.getRange(1, 1, grid.length, width).setValues(grid);
  sh.getRange(1, 1, 1, width).setFontWeight('bold').setBackground('#f1efe8');
  sh.setFrozenRows(1);
  const f = formats[name] || {};
  Object.keys(f).forEach(col => {
    if (grid.length > 1) sh.getRange(2, Number(col) + 1, grid.length - 1, 1).setNumberFormat(f[col]);
  });
  sh.autoResizeColumns(1, width);
}
