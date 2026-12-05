// TypeScript compiler services only; the Python backend owns transformations.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const {createRequire} = require('node:module');
let ts;

function run(input) {
  const root = fs.realpathSync(input.root);
  try { ts=require(process.env.CODEREPLAY_TYPESCRIPT || 'typescript'); }
  catch (error) {
    if (process.env.CODEREPLAY_TYPESCRIPT) throw error;
    try { ts=createRequire(path.join(root,'package.json'))('typescript'); }
    catch { ts=createRequire(path.join(process.cwd(),'package.json'))('typescript'); }
  }
  const inside = p => p === root || p.startsWith(root + path.sep);
  const files = [];
  function visit(dir) {
    for (const entry of fs.readdirSync(dir, {withFileTypes: true}).sort((a,b) => a.name.localeCompare(b.name))) {
      if (entry.isSymbolicLink() || ['node_modules','.git','.venv','dist'].includes(entry.name)) continue;
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) visit(full);
      else if (/\.(?:[cm]?[jt]s|[jt]sx)$/.test(entry.name)) files.push(full);
    }
  }
  visit(root);
  const file = fs.realpathSync(path.join(root, input.path));
  if (!inside(file) || !files.includes(file)) throw Error('Target is not an indexed source file');
  const moving = input.action === 'file_move';
  const nameScanner = ts.createScanner(ts.ScriptTarget.Latest, true, ts.LanguageVariant.Standard, input.new_name || 'unused');
  if (!moving && (nameScanner.scan() !== ts.SyntaxKind.Identifier || nameScanner.scan() !== ts.SyntaxKind.EndOfFileToken)) {
    throw Error('Invalid or reserved JavaScript/TypeScript name');
  }
  let options = {target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.NodeNext,moduleResolution:ts.ModuleResolutionKind.NodeNext,
                 allowJs:true,checkJs:true,noEmit:true,skipLibCheck:true};
  const config = ts.findConfigFile(root, ts.sys.fileExists, 'tsconfig.json');
  if (config) {
    const raw = ts.readConfigFile(config, ts.sys.readFile);
    if (raw.error) throw Error('Cannot read tsconfig');
    const parsed = ts.parseJsonConfigFileContent(raw.config, ts.sys, path.dirname(config));
    if (parsed.errors.length) throw Error('Invalid tsconfig');
    options = {...options,...parsed.options,noEmit:true};
  }
  const text = new Map(files.map(p => [p,fs.readFileSync(p,'utf8')]));
  const host = {getScriptFileNames:()=>files,getScriptVersion:()=> '0',getCurrentDirectory:()=>root,
    getCompilationSettings:()=>options,getDefaultLibFileName:o=>ts.getDefaultLibFilePath(o),
    fileExists:ts.sys.fileExists,readFile:ts.sys.readFile,readDirectory:ts.sys.readDirectory,
    getScriptSnapshot:p=>{
      const value = text.has(p) ? text.get(p) : ts.sys.readFile(p);
      return value === undefined ? undefined : ts.ScriptSnapshot.fromString(value);
    }};
  const service = ts.createLanguageService(host);
  if (moving) {
    const destination = path.resolve(root,input.new_path);
    if (!inside(destination) || fs.existsSync(destination)) throw Error('File move destination is invalid');
    const changes = service.getEditsForFileRename(file,destination,{},{});
    return changes.map(change => {
      if (!inside(change.fileName) || !text.has(change.fileName)) throw Error('File move edits an external file');
      const original=text.get(change.fileName);
      let updated=original, last=original.length+1;
      for (const edit of [...change.textChanges].sort((a,b)=>b.span.start-a.span.start)) {
        if (edit.span.start+edit.span.length>last) throw Error('Overlapping file move edits');
        updated=updated.slice(0,edit.span.start)+edit.newText+updated.slice(edit.span.start+edit.span.length);
        last=edit.span.start;
      }
      return {path:path.relative(root,change.fileName).split(path.sep).join('/'),
              expected_blob:crypto.createHash('sha256').update(fs.readFileSync(change.fileName)).digest('hex'),
              code:updated,old_name:path.basename(file),references:change.textChanges.length};
    });
  }
  const source = service.getProgram().getSourceFile(file);
  const lines = text.get(file).split('\n');
  if (!Number.isInteger(input.line) || input.line < 1 || input.line > lines.length || input.column < 0) throw Error('Invalid source position');
  const utf16column = Array.from(lines[input.line - 1]).slice(0,input.column).join('').length;
  const position = source.getPositionOfLineAndCharacter(input.line - 1,utf16column);
  const info = service.getRenameInfo(file,position,{allowRenameOfImportPath:false});
  if (!info.canRename) throw Error(info.localizedErrorMessage || 'Symbol cannot be renamed');
  if (['property','method','getter','setter'].includes(info.kind) && !input.review_public) throw Error('Property/method contract requires review');
  const definitions = service.getDefinitionAtPosition(file,position) || [];
  if (!definitions.length || definitions.some(d => !inside(d.fileName) || d.fileName.includes('/node_modules/'))) throw Error('External declaration is protected');
  const token = ts.getTokenAtPosition(source,position);
  let ancestor = token.parent;
  while (ancestor && ancestor.kind !== ts.SyntaxKind.SourceFile) {
    if (ts.getCombinedModifierFlags(ancestor) & ts.ModifierFlags.Export && !input.review_public) throw Error('Exported contract requires review');
    ancestor = ancestor.parent;
  }
  for (const [p,code] of text) {
    const scanner = ts.createScanner(ts.ScriptTarget.Latest,true,ts.LanguageVariant.Standard,code);
    for (let kind=scanner.scan();kind!==ts.SyntaxKind.EndOfFileToken;kind=scanner.scan()) {
      if (kind===ts.SyntaxKind.Identifier && scanner.getTokenText()===input.new_name) throw Error('Rename would collide with an existing identifier');
    }
  }
  const locations = service.findRenameLocations(file,position,false,false,true);
  if (!locations || !locations.length) throw Error('No resolved rename references');
  const grouped = new Map();
  for (const location of locations) {
    if (!inside(location.fileName) || !text.has(location.fileName)) throw Error('Rename edits an external/unindexed file');
    if (!grouped.has(location.fileName)) grouped.set(location.fileName,[]);
    grouped.get(location.fileName).push(location);
  }
  const result=[];
  for (const [p,edits] of grouped) {
    const original = text.get(p);
    let updated = original;
    let lastStart = original.length + 1;
    for (const edit of edits.sort((a,b)=>b.textSpan.start-a.textSpan.start)) {
      const {start,length} = edit.textSpan;
      if (start + length > lastStart) throw Error('Overlapping rename edits');
      updated = updated.slice(0,start)+(edit.prefixText||'')+input.new_name+(edit.suffixText||'')+updated.slice(start+length);
      lastStart=start;
    }
    result.push({path:path.relative(root,p).split(path.sep).join('/'),
                 expected_blob:crypto.createHash('sha256').update(fs.readFileSync(p)).digest('hex'),
                 code:updated,old_name:info.displayName,references:edits.length});
    text.set(p,updated);
  }
  // Recreate services with edited snapshots; reject new compiler errors.
  const beforeService = ts.createLanguageService({...host,getScriptSnapshot:p=>{
    const value = files.includes(p) ? fs.readFileSync(p,'utf8') : ts.sys.readFile(p);
    return value===undefined?undefined:ts.ScriptSnapshot.fromString(value);
  }});
  const afterService = ts.createLanguageService(host);
  const diagnostics = svc => files.flatMap(p => [...svc.getSyntacticDiagnostics(p),...svc.getSemanticDiagnostics(p)]);
  const key = d => d.code+':'+ts.flattenDiagnosticMessageText(d.messageText,' ');
  const before = new Set(diagnostics(beforeService).filter(d=>d.category===ts.DiagnosticCategory.Error).map(key));
  if (diagnostics(afterService).some(d=>d.category===ts.DiagnosticCategory.Error && !before.has(key(d)))) throw Error('Rename introduces compiler errors');
  return result;
}

let data='';
process.stdin.setEncoding('utf8');
process.stdin.on('data',chunk=>data+=chunk);
process.stdin.on('end',()=>{
  try { process.stdout.write(JSON.stringify({edits:run(JSON.parse(data))})); }
  catch (error) { process.stdout.write(JSON.stringify({error:error.message})); process.exitCode=1; }
});
