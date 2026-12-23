const richText = (() => {
  function escape(value) {
    return value.replace(/[&<>"']/g, character => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    })[character]);
  }

  function inline(text) {
    return [...text.matchAll(/\x60([^\x60\n]+)\x60|\*\*([^*\n]+)\*\*|\*([^*\n]+)\*|([^*\x60]+|[*\x60])/g)]
      .map(([, code, bold, italic, plain]) => {
        if (code !== undefined) return '<code>' + escape(code) + '</code>';
        if (bold !== undefined) return '<strong>' + escape(bold) + '</strong>';
        if (italic !== undefined) return '<em>' + escape(italic) + '</em>';
        return escape(plain);
      }).join('');
  }

  const listItem = /^\s*(?:([-+*])|(\d+)\.)\s+(.+)/;
  const heading = /^#{1,6}\s+(.+)/;
  const divider = /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/;

  function cells(line) {
    return line.trim().replace(/^\||\|$/g, '').split('|').map(cell => cell.trim());
  }

  function table(lines, index) {
    const columns = cells(lines[index]);
    let cursor = index + 2;
    const rows = [];
    while (cursor < lines.length && lines[cursor].includes('|')) {
      const values = cells(lines[cursor]);
      if (values.length !== columns.length) break;
      rows.push('<tr>' + values.map(value => '<td>' + inline(value) + '</td>').join('') + '</tr>');
      cursor++;
    }
    const header = columns.map(value => '<th scope="col">' + inline(value) + '</th>').join('');
    return {
      html: '<div class="rich-table"><table><thead><tr>' + header +
        '</tr></thead><tbody>' + rows.join('') + '</tbody></table></div>',
      cursor,
    };
  }

  function render(text) {
    const lines = String(text ?? '').replace(/\r\n?/g, '\n').split('\n');
    const blocks = [];
    const startsTable = index => lines[index].includes('|') && divider.test(lines[index + 1] ?? '');
    let cursor = 0;
    while (cursor < lines.length) {
      const line = lines[cursor];
      if (!line.trim()) {
        cursor++;
      } else if (/^\s*\x60{3}/.test(line)) {
        const code = [];
        cursor++;
        while (cursor < lines.length && !/^\s*\x60{3}/.test(lines[cursor])) code.push(lines[cursor++]);
        if (cursor < lines.length) cursor++;
        blocks.push('<pre><code>' + escape(code.join('\n')) + '</code></pre>');
      } else if (heading.test(line)) {
        blocks.push('<h5>' + inline(line.match(heading)[1]) + '</h5>');
        cursor++;
      } else if (startsTable(cursor)) {
        const result = table(lines, cursor);
        blocks.push(result.html);
        cursor = result.cursor;
      } else if (listItem.test(line)) {
        const ordered = Boolean(line.match(listItem)[2]);
        const tag = ordered ? 'ol' : 'ul';
        const items = [];
        while (cursor < lines.length) {
          const match = lines[cursor].match(listItem);
          if (!match || Boolean(match[2]) !== ordered) break;
          items.push('<li>' + inline(match[3]) + '</li>');
          cursor++;
        }
        blocks.push('<' + tag + '>' + items.join('') + '</' + tag + '>');
      } else {
        const paragraph = [inline(line)];
        cursor++;
        while (cursor < lines.length && lines[cursor].trim() && !heading.test(lines[cursor]) &&
               !listItem.test(lines[cursor]) && !/^\s*\x60{3}/.test(lines[cursor]) && !startsTable(cursor)) {
          paragraph.push(inline(lines[cursor++]));
        }
        blocks.push('<p>' + paragraph.join('<br>') + '</p>');
      }
    }
    return blocks.join('');
  }

  return {render};
})();
