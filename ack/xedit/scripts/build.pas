{
  AgentCreationKit (from Sandbox Room's builder): build or update plugins from a spec file (the SPEC parameter), one operation per line, fields
  separated by " | ". Lines starting with # are ignored. Safe to re-run: records and placed references are found
  by editor ID and only created when missing. The spec is the layout's source of truth: every run puts each
  reference where the spec says (a move made by hand in the Creation Kit must be copied into the spec).

    file     | NAME                          select the plugin to work on; created (ESL-flagged) if not loaded
    master   | NAME                          add a master to the current plugin
    header   | PATH | VALUE                  set a field of the current plugin's file header (CNAM author,
                                             SNAM description)
    copy     | SOURCE | NEW_EDID             copy a record (any loaded plugin) into the current plugin as new
    override | SOURCE                        copy a master's record (vanilla, DLC, another mod) into the current
                                             plugin as an override, adding the masters it needs (no dialog); then
                                             `set` its fields. Kept if the plugin already overrides it. @EDID copies
                                             the original record; FILE:XXXXXX copies that file's version of it.
                                             (`set` on a master's record also overrides it; `override` says so)
    new      | SIG | NEW_EDID | PARENT     create an empty record; with PARENT it goes in that record's child
                                             group (INFO under DIAL, ...). INFO has no editor ID: use its form ID.
    set      | EDID | PATH | VALUE           set a field by xEdit path, adding missing parts on the way;
                                             `MODL` is routed to `Model\MODL` (a model file name)
    remove   | EDID | PATH                   remove a field if present
    qstage   | QUST | STAGE_INDEX | TEXT      add a quest stage (log text needs the CK: xEdit cannot add log entries)
    qobj     | QUST | OBJ_INDEX | TEXT        add a quest objective with display text
    fragment | QUST | STAGE | ENTRY | FILE | SCRIPT | FUNC
                                             attach a Papyrus fragment to a quest stage: FILE/SCRIPT are the QF_ script,
                                             FUNC the fragment function. Also adds the VMAD script entry.
    ifragment | DIAL | FLAGS | FILE | SCRIPT | FUNC
                                             attach a fragment to the last INFO of DIAL (INFO has no EDID);
                                             FLAGS: 1 = OnBegin, 2 = OnEnd
    ref      | EDID | CELL | BASE | X Y Z | RX RY RZ | OPTS   place a reference, or update it to match: base,
                                             position and rotation. CELL: an editor ID (interior cells) or
                                             FILE:FORMID (exterior cells); BASE: FILE:FORMID or @EDID.
                                             `refx` is kept as an alias. OPTS: "-" or any of persistent,
                                             scale=N, swap=TOKEN (material swap), radius=N (light radius override)
    prune    | CELL | PREFIX                 delete this plugin's refs in CELL whose editor IDs start with PREFIX
                                             and that no ref operation above placed (taken out of the spec)
    unref    | EDID | CELL                   delete a placed reference if it exists
    prunerecords | PREFIX                    delete this plugin's records (not references) whose editor IDs
                                             start with PREFIX and that no copy/new operation above made
    items    | EDID | TOKEN*COUNT ; ...      replace a container's inventory
                                             CONDITION: "-" or FUNCTION:PARAM:VALUE, run on the player
    script   | EDID | SCRIPTNAME             attach a script (once)
    propremove | EDID | SCRIPTNAME | NAME    drop a script property the script no longer has (if present)
    prop     | EDID | SCRIPTNAME | NAME | TYPE | VALUE   set a script property. TYPE Object, Int32, Float, Bool or
                                             "Array of Object" (VALUE: tokens separated by commas)

  Record tokens (SOURCE, BASE, values): @EDID (searched in every loaded plugin), FILE:XXXXXX (an object ID in
  that file, e.g. Skyrim.esm:0001F4A5) or LAST (the record the previous `new` created). Anything else in a VALUE is
  used as is.
}
unit ACKBuild;

const
  TargetFile = '{{TARGET}}';
  OutDir = '{{OUT}}';
  SpecFile = '{{SPEC}}';

var
  log, cache, refIdx, touched, made, built: TStringList;  // built: files selected by 'file' ops
  ownRefs: TStringList;  // this plugin's references by editor ID, wherever xEdit has them
  ownRefsFile: IInterface;
  cur, refCell: IInterface;
  lastRec: IInterface;  // 'LAST' token: the most recently created record (INFO has no EDID)
  nErr, nOk, nApplied: integer;

function Field(s: string; idx: integer): string;
var
  i, p: integer;
begin
  for i := 0 to idx - 1 do begin
    p := Pos(' | ', s);
    if p = 0 then begin
      Result := '';
      Exit;
    end;
    s := Copy(s, p + 3, Length(s));
  end;
  p := Pos(' | ', s);
  if p > 0 then
    s := Copy(s, 1, p - 1);
  Result := Trim(s);
end;

procedure Err(s: string);
begin
  log.Add('ERROR  ' + s);
  Inc(nErr);
end;

function FileByName(name: string): IInterface;
var
  i: integer;
begin
  Result := nil;
  for i := 0 to FileCount - 1 do
    if SameText(GetFileName(FileByIndex(i)), name) then
      Result := FileByIndex(i);
end;

// Depth-first search for a record by editor ID under a group. Interior cell blocks are always searched;
// the placed references under each cell only when refs is true (the game masters hold millions of them).
function FindInGroup(g: IInterface; edid: string; refs: boolean): IInterface;
var
  i: integer;
  e: IInterface;
begin
  Result := nil;
  for i := 0 to ElementCount(g) - 1 do begin
    e := ElementByIndex(g, i);
    if Signature(e) = 'GRUP' then begin
      if refs or (GroupType(e) = 2) or (GroupType(e) = 3) then
        Result := FindInGroup(e, edid, refs);
    end
    else if SameText(EditorID(e), edid) then
      Result := e;
    if Assigned(Result) then
      Exit;
  end;
end;

function FindInFile(f: IInterface; edid: string): IInterface;
var
  i: integer;
  g: IInterface;
begin
  Result := nil;
  for i := 0 to ElementCount(f) - 1 do begin
    g := ElementByIndex(f, i);
    if Signature(g) <> 'GRUP' then
      Continue;
    Result := MainRecordByEditorID(g, edid);
    if not Assigned(Result) and (Pos('CELL', Name(g)) > 0) then
      Result := FindInGroup(g, edid, SameText(ExtractFileExt(GetFileName(f)), '.esp'));
    if Assigned(Result) then
      Exit;
  end;
end;

// Winning record for an editor ID, searching the last loaded plugin first.
function FindAny(edid: string): IInterface;
var
  i: integer;
begin
  i := cache.IndexOf(edid);
  if i >= 0 then begin
    Result := ObjectToElement(cache.Objects[i]);
    Exit;
  end;
  Result := nil;
  for i := FileCount - 1 downto 0 do begin
    Result := FindInFile(FileByIndex(i), edid);
    if Assigned(Result) then begin
      cache.AddObject(edid, Result);
      Exit;
    end;
  end;
end;

function Remember(edid: string; r: IInterface): IInterface;
begin
  cache.AddObject(edid, r);
  Result := r;
end;

// A record token: @EDID (searched in every loaded plugin), FILE:FORMID, or a plain editor ID. The plain form is
// what an interior CELL looks like in a spec (`QASmoke`); exterior cells have no EDID and use FILE:FORMID. One
// token for both keeps `ref` a single operation whatever the cell is.
function Token(t: string): IInterface;
var
  p: integer;
  f: IInterface;
begin
  Result := nil;
  t := Trim(t);
  if Copy(t, 1, 1) = '@' then
    Result := FindAny(Copy(t, 2, Length(t)))
  else begin
    p := Pos(':', t);
    if p > 0 then begin
      f := FileByName(Copy(t, 1, p - 1));
      if Assigned(f) then
        Result := RecordByFormID(f, (GetLoadOrder(f) shl 24) or StrToInt('$' + Copy(t, p + 1, Length(t))), True);
    end
    else
      Result := FindAny(t);
  end;
  if not Assigned(Result) then
    Err('unknown record ' + t);
end;

// A value for SetEditValue: record tokens become load-order FormIDs.
function Value(v: string): string;
var
  r: IInterface;
begin
  Result := v;
  if (Copy(v, 1, 1) = '@') or ((Pos('.es', v) > 0) and (Pos(':', v) > 0)) then begin
    r := Token(v);
    if Assigned(r) then
      Result := IntToHex(GetLoadOrderFormID(r), 8);
  end;
end;

// Element at PATH, created part by part if missing.
function Ensure(e: IInterface; path: string): IInterface;
var
  p: integer;
  part: string;
  next: IInterface;
begin
  Result := e;
  while path <> '' do begin
    p := Pos('\', path);
    if p > 0 then begin
      part := Copy(path, 1, p - 1);
      path := Copy(path, p + 1, Length(path));
    end
    else begin
      part := path;
      path := '';
    end;
    next := ElementByPath(Result, part);
    if not Assigned(next) then
      next := Add(Result, part, True);
    if not Assigned(next) then begin
      Result := nil;
      Exit;
    end;
    Result := next;
  end;
end;

function Rec(edid: string): IInterface;
begin
  if (edid = 'LAST') and Assigned(lastRec) then begin
    Result := lastRec;
    Exit;
  end;
  Result := FindAny(edid);
  if not Assigned(Result) then
    Err('record not found: ' + edid);
end;

// The current plugin's version of a record: itself if it lives there, else an override (created if missing).
function InCur(r: IInterface): IInterface;
var
  i: integer;
  m: IInterface;
begin
  if Equals(GetFile(r), cur) then begin
    Result := r;
    Exit;
  end;
  m := MasterOrSelf(r);
  for i := 0 to OverrideCount(m) - 1 do
    if Equals(GetFile(OverrideByIndex(m, i)), cur) then begin
      Result := OverrideByIndex(m, i);
      Exit;
    end;
  // Deep copy. A shallow one is an empty record (MOVT: 0 of 5 subrecords; CELL: 2 of 8), so a `set` on it wiped
  // every other field of the base game's record. As an override (not new) even a cell's deep copy is the cell
  // record alone: what is placed in it is not copied (checked on QASmoke, 2026-12-04).
  Result := wbCopyElementToFile(r, cur, False, True);
end;

procedure OpFile(name: string);
begin
  cur := FileByName(name);
  if not Assigned(cur) then begin
    cur := AddNewFileName(name, True);
    // IDs below 0x800 are reserved and an ESL must use 0x800-0xFFF: start there before adding records.
    SetElementNativeValues(ElementByIndex(cur, 0), 'HEDR\Next Object ID', $800);
    log.Add('created ' + name);
  end;
  if built.IndexOf(name) < 0 then
    built.Add(name);
  cache.Clear;
  refCell := nil;
end;

procedure OpCopy(src, edid: string);
var
  s, r: IInterface;
begin
  made.Add(edid);
  if Assigned(FindInFile(cur, edid)) then
    Exit;
  s := Token(src);
  if not Assigned(s) then
    Exit;
  r := wbCopyElementToFile(s, cur, True, Signature(s) <> 'CELL');
  SetEditorID(r, edid);
  Remember(edid, r);
  log.Add('copied ' + src + ' -> ' + edid);
end;

procedure OpOverride(src: string);
var
  s, r, srcFile: IInterface;
  i: integer;
begin
  s := Token(src);
  if not Assigned(s) then
    Exit;
  if Copy(src, 1, 1) = '@' then
    s := MasterOrSelf(s);  // @EDID: the original record, not whichever mod loaded last changed it
  if Equals(GetFile(MasterOrSelf(s)), cur) then begin
    Err(src + ' is the current plugin''s own record, not a master''s');
    Exit;
  end;
  // the record's file and its masters, added the way `master` does: AddRequiredElementMasters asks in a dialog
  srcFile := GetFile(s);
  for i := 0 to MasterCount(srcFile) - 1 do
    AddMasterIfMissing(cur, GetFileName(MasterByIndex(srcFile, i)));
  AddMasterIfMissing(cur, GetFileName(srcFile));
  r := InCur(s);
  log.Add('override ' + src + ' (' + IntToHex(FormID(r), 8) + ')');
end;

procedure OpNew(sig, edid, parent: string);
var
  g, r: IInterface;
begin
  made.Add(edid);
  if Assigned(FindInFile(cur, edid)) then
    Exit;
  if parent <> '' then begin
    // Nested records (INFO under DIAL, ...) live in a child group of their parent, not in a top-level group.
    r := Rec(parent);
    if not Assigned(r) then begin
      Err('cannot create ' + edid + ': parent ' + parent + ' not found');
      Exit;
    end;
    g := ChildGroup(InCur(r));
    if not Assigned(g) then
      g := Add(InCur(r), sig, True);
    if (sig = 'INFO') and Assigned(g) and (ElementCount(g) > 0) then
      r := ElementByIndex(g, ElementCount(g) - 1)  // INFO has no EDID: reuse the one this spec made
    else
      r := Add(g, sig, True);
  end else begin
    g := GroupBySignature(cur, sig);
    if not Assigned(g) then
      g := Add(cur, sig, True);
    r := Add(g, sig, True);
  end;
  SetEditorID(r, edid);
  lastRec := r;
  Remember(edid, r);
  log.Add('new ' + sig + ' ' + edid);
end;

procedure OpSet(edid, path, v: string);
var
  r, e: IInterface;
begin
  r := Rec(edid);
  if not Assigned(r) then
    Exit;
  r := InCur(r);
  // A record's model is a struct named Model; its MODL child is the file name. Addressing MODL at the top
  // level resolves to the struct, whose value xEdit refuses to edit, so create/reach the child instead.
  if path = 'MODL' then begin
    e := Ensure(r, 'Model\MODL');
    if not Assigned(e) then
      e := Ensure(r, path);
  end else
    e := Ensure(r, path);
  if not Assigned(e) then begin
    Err('cannot create ' + edid + ' \ ' + path);
    Exit;
  end;
  v := StringReplace(v, '\n', #13#10, [rfReplaceAll]);  // the spec writes line breaks as \n

  SetEditValue(e, Value(v));
  // record links read back as 'EDID "Name" [SIG:ID]', so only check plain values
  if (Value(v) = v) and (GetEditValue(e) <> v) then
    log.Add('NOTE   ' + edid + ' \ ' + path + ' = "' + GetEditValue(e) + '" (asked "' + v + '")');
end;

function FindStage(q: IInterface; idx: integer): IInterface;
var
  stages, s: IInterface;
  i: integer;
begin
  stages := ElementByPath(q, 'Stages');
  if Assigned(stages) then
    for i := 0 to ElementCount(stages) - 1 do begin
      s := ElementByIndex(stages, i);
      if Assigned(s) and (GetNativeValue(ElementByPath(s, 'INDX\Stage Index')) = idx) then begin
        Result := s;
        Exit;
      end;
    end;
  Result := nil;
end;

procedure OpQStage(edid, idx, text: string);
var
  q, stages, st, les, le, f: IInterface;
begin
  q := InCur(Rec(edid));
  if not Assigned(q) then Exit;
  stages := Ensure(q, 'Stages');
  if not Assigned(stages) then begin Err('cannot create Stages on ' + edid); Exit; end;
  st := FindStage(q, StrToIntDef(idx, 0));
  if not Assigned(st) then begin
    // RArrayS creation leaves one default element (INDX 0): reuse it instead of leaving an empty stage behind
    if (ElementCount(stages) = 1) and
       (GetNativeValue(ElementByPath(ElementByIndex(stages, 0), 'INDX\Stage Index')) = 0) then
      st := ElementByIndex(stages, 0)
    else
      st := Add(stages, 'Stage', True);
  end;
  SetNativeValue(ElementByPath(st, 'INDX\Stage Index'), StrToIntDef(idx, 0));
  if text <> '' then begin
    les := ElementByPath(st, 'Log Entries');
    if not Assigned(les) then les := Add(st, 'Log Entries', True);
    if not Assigned(les) then les := Add(st, 'Log Entry', True);
    if not Assigned(les) then begin
      log.Add('NOTE   ' + edid + ': xEdit cannot add Log Entries here (stage stays silent); add the text in the CK');
      Exit;
    end;
    if ElementCount(les) > 0 then
      le := ElementByIndex(les, 0)
    else
      le := Add(les, 'Log Entry', True);
    if not Assigned(le) then begin Err('cannot create Log Entry on ' + edid); Exit; end;
    SetNativeValue(ElementByPath(le, 'QSDT'), 0);
    SetEditValue(ElementByPath(le, 'CNAM'), Value(text));
  end;
  log.Add('stage ' + idx + ' on ' + edid);
end;

procedure OpQObj(edid, idx, text: string);
var
  q, objs, ob, o: IInterface;
  i: integer;
begin
  q := InCur(Rec(edid));
  if not Assigned(q) then Exit;
  objs := Ensure(q, 'Objectives');
  ob := nil;
  if Assigned(objs) then
    for i := 0 to ElementCount(objs) - 1 do begin
      o := ElementByIndex(objs, i);
      if Assigned(o) and (GetNativeValue(ElementByPath(o, 'QOBJ')) = StrToIntDef(idx, 0)) then begin
        ob := o;
        Break;
      end;
    end;
  if not Assigned(ob) and Assigned(objs) then begin
    if (ElementCount(objs) = 1) and (GetNativeValue(ElementByPath(ElementByIndex(objs, 0), 'QOBJ')) = 0) then
      ob := ElementByIndex(objs, 0)
    else
      ob := Add(objs, 'Objective', True);
  end;
  if not Assigned(ob) then begin Err('cannot create Objective on ' + edid); Exit; end;
  SetNativeValue(ElementByPath(ob, 'QOBJ'), StrToIntDef(idx, 0));
  SetNativeValue(ElementByPath(ob, 'FNAM'), 0);
  SetEditValue(ElementByPath(ob, 'NNAM'), Value(text));
  log.Add('objective ' + idx + ' on ' + edid);
end;

procedure OpFragment(edid, stage, entry, fname, sname, func: string);
var
  q, v, sf, frags, f, scr, se: IInterface;
begin
  q := InCur(Rec(edid));
  if not Assigned(q) then Exit;
  v := Ensure(q, 'VMAD');
  sf := Ensure(v, 'Script Fragments');
  if not Assigned(sf) then begin Err('cannot create Script Fragments on ' + edid); Exit; end;
  SetNativeValue(ElementByPath(sf, 'Extra bind data version'), 2);
  SetEditValue(ElementByPath(sf, 'FileName'), Value(fname));
  scr := ElementByPath(v, 'Scripts');
  if not Assigned(scr) then scr := Add(v, 'Scripts', True);
  if Assigned(scr) then begin
    se := Add(scr, 'Script', True);
    if Assigned(se) then SetEditValue(ElementByPath(se, 'ScriptName'), Value(sname));
  end;
  frags := Ensure(sf, 'Fragments');
  f := Add(frags, 'Fragment', True);
  SetNativeValue(ElementByPath(f, 'Quest Stage'), StrToIntDef(stage, 0));
  SetNativeValue(ElementByPath(f, 'Log Entry'), StrToIntDef(entry, 0));
  SetEditValue(ElementByPath(f, 'ScriptName'), Value(sname));
  SetEditValue(ElementByPath(f, 'FragmentName'), Value(func));
  SetNativeValue(ElementByPath(sf, 'FragmentCount'), ElementCount(frags));
  log.Add('fragment ' + func + ' on ' + edid + ' stage ' + stage);
end;

procedure OpInfoFragment(dial, flags, fname, sname, func: string);
var
  d, g, i, v, sf, frags, f, scr, se: IInterface;
begin
  d := InCur(Rec(dial));
  if not Assigned(d) then Exit;
  g := ChildGroup(d);
  if not Assigned(g) or (ElementCount(g) = 0) then begin
    Err('no INFO under ' + dial + ' to attach a fragment to');
    Exit;
  end;
  i := ElementByIndex(g, ElementCount(g) - 1);
  if not Assigned(i) then Exit;
  v := Ensure(i, 'VMAD');
  scr := ElementByPath(v, 'Scripts');
  if not Assigned(scr) then scr := Add(v, 'Scripts', True);
  if Assigned(scr) then begin
    se := Add(scr, 'Script', True);
    if Assigned(se) then SetEditValue(ElementByPath(se, 'ScriptName'), Value(sname));
  end;
  sf := Ensure(v, 'Script Fragments');
  if not Assigned(sf) then begin Err('cannot create Script Fragments on ' + dial); Exit; end;
  SetNativeValue(ElementByPath(sf, 'Extra bind data version'), 2);
  SetNativeValue(ElementByPath(sf, 'Flags'), StrToIntDef(flags, 0));
  SetEditValue(ElementByPath(sf, 'FileName'), Value(fname));
  frags := Ensure(sf, 'Fragments');
  f := Add(frags, 'Fragment', True);
  SetEditValue(ElementByPath(f, 'ScriptName'), Value(sname));
  SetEditValue(ElementByPath(f, 'FragmentName'), Value(func));
  log.Add('fragment ' + func + ' on ' + dial);
end;

procedure OpRemove(edid, path: string);
var
  r: IInterface;
begin
  r := Rec(edid);
  if Assigned(r) and Assigned(ElementByPath(r, path)) then
    RemoveElement(InCur(r), path);
end;

procedure SetXYZ(r: IInterface; path, xyz: string);
var
  sl: TStringList;
begin
  sl := TStringList.Create;
  sl.Delimiter := ' ';
  sl.DelimitedText := xyz;
  SetElementEditValues(r, path + '\X', sl[0]);
  SetElementEditValues(r, path + '\Y', sl[1]);
  SetElementEditValues(r, path + '\Z', sl[2]);
  sl.Free;
end;

// Placed references of the current plugin's version of one cell, by editor ID (built once per cell: searching
// the cell for every reference is quadratic and the room has well over a thousand of them).
procedure IndexGroup(g: IInterface);
var
  i: integer;
  e: IInterface;
begin
  for i := 0 to ElementCount(g) - 1 do begin
    e := ElementByIndex(g, i);
    if Signature(e) = 'GRUP' then
      IndexGroup(e)
    else if EditorID(e) <> '' then
      refIdx.AddObject(EditorID(e), e);
  end;
end;

procedure UseCell(cell: IInterface);
begin
  if Assigned(refCell) and Equals(refCell, cell) then
    Exit;
  refCell := cell;
  refIdx.Clear;
  touched.Clear;
  IndexGroup(ChildGroup(cell));
end;

// Every reference this plugin has, by editor ID. xEdit moves a persistent reference into the worldspace's
// persistent cell when it is marked persistent, so on the next run it is no longer under the cell the spec names
// and a cell-only index would create it again (a duplicate on every re-run).
procedure IndexOwnRefs;
var
  i: integer;
  e: IInterface;
begin
  ownRefs.Clear;
  for i := 0 to RecordCount(cur) - 1 do begin
    e := RecordByIndex(cur, i);
    if ((Signature(e) = 'REFR') or (Signature(e) = 'ACHR')) and (EditorID(e) <> '') then
      ownRefs.AddObject(EditorID(e), e);
  end;
  ownRefsFile := cur;
end;

function FindOwnRef(edid: string): IInterface;
var
  i: integer;
begin
  Result := nil;
  if not Assigned(ownRefsFile) or not Equals(ownRefsFile, cur) then
    IndexOwnRefs;
  i := ownRefs.IndexOf(edid);
  if i >= 0 then
    Result := ObjectToElement(ownRefs.Objects[i]);
end;

// OPTS: "-" or space-separated persistent, scale=N, swap=TOKEN (material swap), radius=N (light radius)
function Opt(opts, key: string): string;
var
  sl: TStringList;
  i: integer;
begin
  Result := '';
  sl := TStringList.Create;
  sl.Delimiter := ' ';
  sl.StrictDelimiter := True;
  sl.DelimitedText := opts;
  for i := 0 to sl.Count - 1 do begin
    if sl[i] = key then
      Result := 'yes'
    else if Copy(sl[i], 1, Length(key) + 1) = key + '=' then
      Result := Copy(sl[i], Length(key) + 2, Length(sl[i]));
  end;
  sl.Free;
end;

procedure SetOrRemove(r: IInterface; path, v: string);
begin
  if v <> '' then
    SetElementEditValues(r, path, Value(v))
  else if Assigned(ElementByPath(r, path)) then
    RemoveElement(r, path);
end;

// Place a reference, or bring an existing one in line with the spec (base, position, rotation, options).
procedure OpRefImpl(edid: string; cell, b: IInterface; pos, rot, opts: string);
var
  r: IInterface;
  i: integer;
  existing: boolean;
  before: string;
begin
  if not Assigned(cell) or not Assigned(b) then
    Exit;
  cell := InCur(cell);
  UseCell(cell);
  i := refIdx.IndexOf(edid);
  existing := i >= 0;
  if existing then
    r := ObjectToElement(refIdx.Objects[i])
  else begin
    r := FindOwnRef(edid);
    if Assigned(r) then begin
      existing := True;
      refIdx.AddObject(edid, r);  // found where xEdit moved it (persistent cell); update in place
    end
    else begin
      r := Add(cell, 'REFR', True);
      SetEditorID(r, edid);
      if Opt(opts, 'persistent') <> '' then
        SetIsPersistent(r, True);
      refIdx.AddObject(edid, r);
      ownRefs.AddObject(edid, r);
      log.Add('placed ' + edid);
    end;
  end;
  if (Opt(opts, 'persistent') <> '') and not GetIsPersistent(r) then
    SetIsPersistent(r, True);
  before := GetElementEditValues(r, 'NAME') + GetElementEditValues(r, 'DATA\Position\X') +
    GetElementEditValues(r, 'DATA\Position\Y') + GetElementEditValues(r, 'DATA\Rotation\Z');
  SetElementEditValues(r, 'NAME', IntToHex(GetLoadOrderFormID(b), 8));
  SetXYZ(r, 'DATA\Position', pos);
  SetXYZ(r, 'DATA\Rotation', rot);
  if existing and (before <> GetElementEditValues(r, 'NAME') + GetElementEditValues(r, 'DATA\Position\X') +
    GetElementEditValues(r, 'DATA\Position\Y') + GetElementEditValues(r, 'DATA\Rotation\Z')) then
    log.Add('updated ' + edid);
  SetOrRemove(r, 'XSCL', Opt(opts, 'scale'));
  SetOrRemove(r, 'XMSP', Opt(opts, 'swap'));
  SetOrRemove(r, 'XRDS', Opt(opts, 'radius'));
  touched.Add(edid);
  Remember(edid, r);
end;

// ref (refx kept as an alias): CELL is an editor ID (interior cells) or FILE:FORMID (exterior cells); BASE is a
// record token (FILE:FORMID or @EDID).
procedure OpRef(edid, cellId, base, pos, rot, opts: string);
begin
  OpRefImpl(edid, Token(cellId), Token(base), pos, rot, opts);
end;

// Delete this plugin's references in the cell whose editor IDs start with PREFIX and were not placed by this
// run's ref operations (things taken out of the spec). Run it after the cell's last ref operation.
procedure OpPrune(cellId, prefix: string);
var
  cell, r: IInterface;
  i: integer;
begin
  cell := Rec(cellId);
  if not Assigned(cell) then
    Exit;
  UseCell(InCur(cell));
  for i := refIdx.Count - 1 downto 0 do
    if (Copy(refIdx[i], 1, Length(prefix)) = prefix) and (touched.IndexOf(refIdx[i]) < 0) then begin
      r := ObjectToElement(refIdx.Objects[i]);
      log.Add('removed ' + refIdx[i]);
      refIdx.Delete(i);
      Remove(r);
    end;
end;

// Records the spec no longer makes (a chest taken out of the layout). Run after the prune of the
// references that placed them.
procedure OpPruneRecords(prefix: string);
var
  i, k: integer;
  r: IInterface;
  sig, edid: string;
begin
  for i := RecordCount(cur) - 1 downto 0 do begin
    r := RecordByIndex(cur, i);
    if not (IsMaster(r) and Equals(GetFile(r), cur)) then
      Continue;
    sig := Signature(r);
    edid := EditorID(r);
    if (sig = 'REFR') or (sig = 'ACHR') or (sig = 'CELL') or (sig = 'NAVM') or (sig = 'WRLD') then
      Continue;
    if (Copy(edid, 1, Length(prefix)) <> prefix) or (made.IndexOf(edid) >= 0) then
      Continue;
    k := cache.IndexOf(edid);
    if k >= 0 then
      cache.Delete(k);
    log.Add('removed record ' + sig + ' ' + edid);
    Remove(r);
  end;
end;

procedure OpHeader(path, v: string);
var
  h, e: IInterface;
begin
  h := ElementByIndex(cur, 0);  // the file header (TES4)
  e := ElementByPath(h, path);
  if not Assigned(e) then
    e := Add(h, path, True);
  if not Assigned(e) then begin
    Err('cannot add header field ' + path);
    Exit;
  end;
  SetEditValue(e, StringReplace(v, '\n', #13#10, [rfReplaceAll]));
end;

procedure OpUnref(edid, cellId: string);
var
  cell, r: IInterface;
begin
  cell := FindAny(cellId);
  if not Assigned(cell) then
    Exit;
  r := FindInGroup(ChildGroup(InCur(cell)), edid, True);
  if Assigned(r) then begin
    Remove(r);
    log.Add('removed ' + edid);
  end;
end;

procedure OpItems(edid, list: string);
var
  r, items, it: IInterface;
  sl: TStringList;
  i, p: integer;
  t: string;
begin
  r := Rec(edid);
  if not Assigned(r) then
    Exit;
  r := InCur(r);
  RemoveElement(r, 'Items');
  RemoveElement(r, 'COCT');
  sl := TStringList.Create;
  sl.Delimiter := ';';
  sl.StrictDelimiter := True;
  sl.DelimitedText := list;
  items := Add(r, 'Items', True);
  for i := 0 to sl.Count - 1 do begin
    t := Trim(sl[i]);
    if t = '' then
      Continue;
    p := Pos('*', t);
    if i = 0 then
      it := ElementByIndex(items, 0)
    else
      it := ElementAssign(items, HighInteger, nil, False);
    SetElementEditValues(it, 'CNTO\Item', Value(Copy(t, 1, p - 1)));
    SetElementEditValues(it, 'CNTO\Count', Copy(t, p + 1, Length(t)));
  end;
  log.Add(Format('%s: %d items', [edid, ElementCount(items)]));
  sl.Free;
end;

function ScriptEntry(r: IInterface; scriptName: string): IInterface;
var
  scripts: IInterface;
  i: integer;
begin
  Result := nil;
  scripts := ElementByPath(r, 'VMAD\Scripts');
  for i := 0 to ElementCount(scripts) - 1 do
    if SameText(GetElementEditValues(ElementByIndex(scripts, i), 'ScriptName'), scriptName) then
      Result := ElementByIndex(scripts, i);
end;

procedure OpScript(edid, scriptName: string);
var
  r, scripts, s: IInterface;
begin
  r := Rec(edid);
  if not Assigned(r) then
    Exit;
  r := InCur(r);
  if not Assigned(ScriptEntry(r, scriptName)) then begin
    if not Assigned(ElementByPath(r, 'VMAD')) then
      Add(r, 'VMAD', True);
    scripts := ElementByPath(r, 'VMAD\Scripts');
    s := ElementAssign(scripts, HighInteger, nil, False);
    SetElementEditValues(s, 'ScriptName', scriptName);
  end;
  // a new VMAD comes with an empty fragment block; these scripts use events, not fragments. Quests must keep
  // theirs (the CK rejects a quest VMAD without its fragment header).
  if Signature(r) <> 'QUST' then
    RemoveElement(ElementByPath(r, 'VMAD'), 'Script Fragments');
  if not Assigned(ScriptEntry(r, scriptName)) then
    Err(Format('%s: script %s was not attached (VMAD present %s, %d scripts, record %s)', [edid, scriptName,
      IntToStr(Ord(Assigned(ElementByPath(r, 'VMAD')))), ElementCount(ElementByPath(r, 'VMAD\Scripts')),
      Name(r)]));
end;

procedure OpPropRemove(edid, scriptName, propName: string);
var
  r, s, props: IInterface;
  i: integer;
begin
  r := Rec(edid);
  if not Assigned(r) then
    Exit;
  r := InCur(r);
  s := ScriptEntry(r, scriptName);
  if not Assigned(s) then
    Exit;
  props := ElementByPath(s, 'Properties');
  for i := ElementCount(props) - 1 downto 0 do
    if SameText(GetElementEditValues(ElementByIndex(props, i), 'propertyName'), propName) then begin
      RemoveElement(props, i);
      log.Add('removed property ' + edid + '.' + propName);
    end;
end;

procedure OpProp(edid, scriptName, propName, typ, v: string);
var
  r, s, props, p, arr, el: IInterface;
  i: integer;
  sl: TStringList;
begin
  r := Rec(edid);
  if not Assigned(r) then
    Exit;
  r := InCur(r);
  s := ScriptEntry(r, scriptName);
  if not Assigned(s) then begin
    Err(edid + ' has no script ' + scriptName);
    Exit;
  end;
  props := ElementByPath(s, 'Properties');
  if not Assigned(props) then
    props := Add(s, 'Properties', True);
  p := nil;
  for i := 0 to ElementCount(props) - 1 do
    if SameText(GetElementEditValues(ElementByIndex(props, i), 'propertyName'), propName) then
      p := ElementByIndex(props, i);
  if not Assigned(p) then
    p := ElementAssign(props, HighInteger, nil, False);
  SetElementEditValues(p, 'propertyName', propName);
  SetElementEditValues(p, 'Type', typ);
  if typ = 'Object' then begin
    SetElementEditValues(p, 'Value\Object Union\Object v2\FormID', Value(v));
    if GetNativeValue(ElementByPath(p, 'Value\Object Union\Object v2\FormID')) = 0 then
      Err(edid + '.' + propName + ': ' + v + ' did not resolve');
  end
  else if typ = 'Array of Object' then begin
    arr := ElementByPath(p, 'Value\Array of Object');
    while ElementCount(arr) > 0 do
      RemoveElement(arr, 0);
    sl := TStringList.Create;
    sl.Delimiter := ',';
    sl.StrictDelimiter := True;
    sl.DelimitedText := v;
    for i := 0 to sl.Count - 1 do begin
      // the new element is the Object Union itself
      el := ElementAssign(arr, HighInteger, nil, False);
      SetElementEditValues(el, 'Object v2\FormID', Value(Trim(sl[i])));
      if GetNativeValue(ElementByPath(el, 'Object v2\FormID')) = 0 then
        Err(edid + '.' + propName + '[' + IntToStr(i) + ']: ' + Trim(sl[i]) + ' did not resolve');
    end;
    sl.Free;
  end
  else begin
    // a scalar's value sits directly on the property (Value = ...), not under a Value\<type> node
    SetElementEditValues(p, 'Value', v);
    if (typ <> 'String') and (StrToFloatDef(GetElementEditValues(p, 'Value'), -1e30) <> StrToFloatDef(v, 1e30))
      and not SameText(GetElementEditValues(p, 'Value'), v) then
      Err(Format('%s.%s: asked %s, got %s', [edid, propName, v, GetElementEditValues(p, 'Value')]));
  end;
end;

// Give records whose object ID is past an ESL's 0xFFF a free ID inside the range, repointing everything that
// refers to them. The Creation Kit numbers new navmeshes from its own counter (0x15D8 once), and Compact Active
// File Form IDs does not always catch them; xEdit then refuses to save the ESL.
function FirstOutOfRange(f: IInterface): IInterface;
var
  i: integer;
  e: IInterface;
begin
  Result := nil;
  for i := 0 to RecordCount(f) - 1 do begin
    e := RecordByIndex(f, i);
    if IsMaster(e) and Equals(GetFile(e), f) and ((FormID(e) and $FFFFFF) > $FFF) then begin
      Result := e;
      Exit;
    end;
  end;
end;

procedure FixOutOfRangeIDs(f: IInterface);
var
  i, j, id, free: integer;
  e, user: IInterface;
  used: TStringList;
  oldID, newID: cardinal;
begin
  used := TStringList.Create;
  used.Sorted := True;
  for i := 0 to RecordCount(f) - 1 do begin
    e := RecordByIndex(f, i);
    if IsMaster(e) and Equals(GetFile(e), f) then
      used.Add(IntToHex(FormID(e) and $FFFFFF, 6));
  end;
  free := $800;
  // one at a time, rescanning: renumbering re-sorts the file's records, so indexes shift under a loop
  e := FirstOutOfRange(f);
  while Assigned(e) do begin
    id := FormID(e) and $FFFFFF;
    while used.IndexOf(IntToHex(free, 6)) >= 0 do
      Inc(free);
    if free > $FFF then begin
      Err(GetFileName(f) + ': no free ESL object ID left for ' + Name(e));
      Break;
    end;
    oldID := GetLoadOrderFormID(e);
    newID := (oldID and $FFFFF000) or free;  // a light plugin keeps its slot in bits 12-23
    for j := ReferencedByCount(e) - 1 downto 0 do begin
      user := ReferencedByIndex(e, j);
      CompareExchangeFormID(user, oldID, newID);
    end;
    SetLoadOrderFormID(e, newID);
    used.Add(IntToHex(free, 6));
    log.Add(Format('%s: renumbered %s [%x] to %x', [GetFileName(f), Signature(e), id, free]));
    e := FirstOutOfRange(f);
  end;
  used.Free;
end;

// Point the header's next object ID just past the highest ID in use. The CK hands out new IDs from it, and an
// ESL must stay within 0xFFF (a CK-generated navmesh once got 0x1010 from a stale counter).
procedure FixNextObjectID(f: IInterface);
var
  i, id, top: integer;
  e: IInterface;
begin
  top := $800;
  for i := 0 to RecordCount(f) - 1 do begin
    e := RecordByIndex(f, i);
    if IsMaster(e) and Equals(GetFile(e), f) then begin
      id := FormID(e) and $FFFFFF;
      if id >= top then
        top := id + 1;
    end;
  end;
  SetElementNativeValues(ElementByIndex(f, 0), 'HEDR\Next Object ID', top);
  log.Add(Format('%s: next object ID %x', [GetFileName(f), top]));
end;

function Initialize: integer;
var
  spec, done: TStringList;
  i, errBefore: integer;
  line, op: string;
begin
  nOk := 0;
  nErr := 0;
  nApplied := 0;
  log := TStringList.Create;
  cache := TStringList.Create;
  refIdx := TStringList.Create;
  ownRefs := TStringList.Create;
  ownRefs.Sorted := True;
  touched := TStringList.Create;
  built := TStringList.Create;
  made := TStringList.Create;
  touched.Sorted := True;
  touched.Duplicates := dupIgnore;
  spec := TStringList.Create;
  spec.LoadFromFile(SpecFile);
  cur := FileByName(TargetFile);
  for i := 0 to spec.Count - 1 do begin
    line := spec[i];
    if (Trim(line) = '') or (Copy(Trim(line), 1, 1) = '#') then
      Continue;
    op := Field(line, 0);
    errBefore := nErr;
    if op = 'file' then OpFile(Field(line, 1))
    else if op = 'master' then AddMasterIfMissing(cur, Field(line, 1))
    else if op = 'header' then OpHeader(Field(line, 1), Field(line, 2))
    else if op = 'copy' then OpCopy(Field(line, 1), Field(line, 2))
    else if op = 'override' then OpOverride(Field(line, 1))
    else if op = 'new' then OpNew(Field(line, 1), Field(line, 2), Field(line, 3))
    else if op = 'qstage' then OpQStage(Field(line, 1), Field(line, 2), Field(line, 3))
    else if op = 'qobj' then OpQObj(Field(line, 1), Field(line, 2), Field(line, 3))
    else if op = 'fragment' then OpFragment(Field(line, 1), Field(line, 2), Field(line, 3), Field(line, 4), Field(line, 5), Field(line, 6))
    else if op = 'ifragment' then OpInfoFragment(Field(line, 1), Field(line, 2), Field(line, 3), Field(line, 4), Field(line, 5))
    else if op = 'set' then OpSet(Field(line, 1), Field(line, 2), Field(line, 3))
    else if op = 'remove' then OpRemove(Field(line, 1), Field(line, 2))
    else if (op = 'ref') or (op = 'refx') then OpRef(Field(line, 1), Field(line, 2), Field(line, 3), Field(line, 4), Field(line, 5), Field(line, 6))
    else if op = 'unref' then OpUnref(Field(line, 1), Field(line, 2))
    else if op = 'prune' then OpPrune(Field(line, 1), Field(line, 2))
    else if op = 'prunerecords' then OpPruneRecords(Field(line, 1))
    else if op = 'items' then OpItems(Field(line, 1), Field(line, 2))
    else if op = 'script' then OpScript(Field(line, 1), Field(line, 2))
    else if op = 'propremove' then OpPropRemove(Field(line, 1), Field(line, 2), Field(line, 3))
    else if op = 'prop' then OpProp(Field(line, 1), Field(line, 2), Field(line, 3), Field(line, 4), Field(line, 5))
    else
      Err('unknown operation on line ' + IntToStr(i + 1) + ': ' + line);
    Inc(nOk);
    // An operation that reported no error did what it was asked (an already-correct record still counts: the
    // spec is a layout, and re-running it is how you prove the layout holds).
    if nErr = errBefore then
      Inc(nApplied);
    if i mod 50 = 0 then begin
      log.SaveToFile(OutDir + 'result.txt');
    end;
  end;
  for i := 0 to FileCount - 1 do
    // ESL range fixes only for light plugins (header flag 0x200); a regular .esp uses the full 24-bit range
    if (built.IndexOf(GetFileName(FileByIndex(i))) >= 0) and
       ((GetElementNativeValues(ElementByIndex(FileByIndex(i), 0), 'Record Header\Record Flags') and $200) <> 0) then begin
      FixOutOfRangeIDs(FileByIndex(i));
      FixNextObjectID(FileByIndex(i));
    end;
  log.Insert(0, Format('%d operations, %d errors, %d applied', [nOk, nErr, nApplied]));
  log.SaveToFile(OutDir + 'result.txt');
  done := TStringList.Create;
  done.Add('ok');
  done.SaveToFile(OutDir + 'DONE.txt');
  done.Free;
  spec.Free;
  cache.Free;
  ownRefs.Free;
  log.Free;
  Result := 0;
end;

end.
