import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.MessageDigest;
import java.util.*;
import javax.lang.model.SourceVersion;
import javax.lang.model.element.*;
import javax.tools.*;
import com.sun.source.tree.*;
import com.sun.source.util.*;

// Uses javac's resolved Elements; it never rewrites identifier-like text globally.
class SemanticRename {
    record Occurrence(Path file, int start, int end, Element element) {}
    static Path root;
    static final Map<Path,String> sources = new TreeMap<>();
    static final List<Occurrence> occurrences = new ArrayList<>();

    static String quote(String value) {
        StringBuilder out = new StringBuilder("\"");
        for (char c : value.toCharArray()) {
            switch (c) {
                case '"': out.append("\\\""); break;
                case '\\': out.append("\\\\"); break;
                case '\n': out.append("\\n"); break;
                case '\r': out.append("\\r"); break;
                case '\t': out.append("\\t"); break;
                default: if (c < 32) out.append(String.format("\\u%04x", (int)c)); else out.append(c);
            }
        }
        return out.append('"').toString();
    }

    static List<Integer> names(String text, String name, int start, int end) {
        List<Integer> found = new ArrayList<>();
        start = Math.max(0,start); end = Math.min(text.length(),end);
        for (int i=text.indexOf(name,start); i>=0 && i+name.length()<=end; i=text.indexOf(name,i+1)) {
            if ((i==0 || !Character.isJavaIdentifierPart(text.charAt(i-1))) &&
                (i+name.length()==text.length() || !Character.isJavaIdentifierPart(text.charAt(i+name.length())))) found.add(i);
        }
        return found;
    }

    static List<CompilationUnitTree> analyze(Map<Path,String> code, boolean collect) throws Exception {
        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        if (compiler == null) throw new Exception("A JDK with the javac compiler module is required");
        DiagnosticCollector<JavaFileObject> diagnostics = new DiagnosticCollector<>();
        List<JavaFileObject> units = new ArrayList<>();
        for (var entry : code.entrySet()) {
            Path file = entry.getKey(); String content = entry.getValue();
            units.add(new SimpleJavaFileObject(file.toUri(),JavaFileObject.Kind.SOURCE) {
                public CharSequence getCharContent(boolean ignore) { return content; }
            });
        }
        try (StandardJavaFileManager manager = compiler.getStandardFileManager(diagnostics,null,StandardCharsets.UTF_8)) {
            JavacTask task = (JavacTask)compiler.getTask(new StringWriter(),manager,diagnostics,
                List.of("-proc:none","-implicit:none","-encoding","UTF-8"),null,units);
            List<CompilationUnitTree> parsed = new ArrayList<>();
            task.parse().forEach(parsed::add); task.analyze();
            for (var diagnostic : diagnostics.getDiagnostics()) {
                if (diagnostic.getKind()==Diagnostic.Kind.ERROR) throw new Exception("Java analysis requires a compiling project: "+diagnostic.getMessage(Locale.ROOT));
            }
            if (!collect) return parsed;
            Trees trees = Trees.instance(task);
            SourcePositions positions = trees.getSourcePositions();
            for (CompilationUnitTree unit : parsed) {
                Path file = Path.of(unit.getSourceFile().toUri()); String text=code.get(file);
                new TreePathScanner<Void,Void>() {
                    void add(Tree node, String name, int start, int end) {
                        Element element=trees.getElement(getCurrentPath());
                        if (element!=null && start>=0 && end<=text.length() && start<end && text.substring(start,end).equals(name))
                            occurrences.add(new Occurrence(file,start,end,element));
                    }
                    int start(Tree n) { return (int)positions.getStartPosition(unit,n); }
                    int end(Tree n) { return (int)positions.getEndPosition(unit,n); }
                    public Void visitIdentifier(IdentifierTree n,Void v) {
                        add(n,n.getName().toString(),start(n),end(n)); return super.visitIdentifier(n,v);
                    }
                    public Void visitMemberSelect(MemberSelectTree n,Void v) {
                        String name=n.getIdentifier().toString(); add(n,name,end(n)-name.length(),end(n)); return super.visitMemberSelect(n,v);
                    }
                    public Void visitMemberReference(MemberReferenceTree n,Void v) {
                        String name=n.getName().toString(); add(n,name,end(n)-name.length(),end(n)); return super.visitMemberReference(n,v);
                    }
                    public Void visitVariable(VariableTree n,Void v) {
                        int from=n.getType()==null?start(n):end(n.getType());
                        int to=n.getInitializer()==null?end(n):start(n.getInitializer());
                        List<Integer> matches=names(text,n.getName().toString(),from,to);
                        if (matches.size()==1) add(n,n.getName().toString(),matches.get(0),matches.get(0)+n.getName().length());
                        return super.visitVariable(n,v);
                    }
                    public Void visitMethod(MethodTree n,Void v) {
                        String name=n.getName().toString();
                        if (!name.equals("<init>")) {
                            int to=n.getBody()==null?end(n):start(n.getBody());
                            List<Integer> matches=names(text,name,start(n),to);
                            for (int i : matches) {
                                int next=i+name.length(); while(next<to && Character.isWhitespace(text.charAt(next))) next++;
                                if (next<to && text.charAt(next)=='(') { add(n,name,i,i+name.length()); break; }
                            }
                        }
                        return super.visitMethod(n,v);
                    }
                    public Void visitClass(ClassTree n,Void v) {
                        String name=n.getSimpleName().toString();
                        if (!name.isEmpty()) {
                            List<Integer> matches=names(text,name,start(n),end(n));
                            if (!matches.isEmpty()) add(n,name,matches.get(0),matches.get(0)+name.length());
                        }
                        return super.visitClass(n,v);
                    }
                }.scan(unit,null);
            }
        }
        return List.of();
    }

    static String run(String[] args) throws Exception {
        root=Path.of(args[0]).toRealPath(); Path file=root.resolve(args[1]).toRealPath();
        if (!file.startsWith(root)) throw new Exception("Target escapes the project");
        String newName=args[4]; boolean reviewed=Boolean.parseBoolean(args[5]);
        if (!SourceVersion.isIdentifier(newName) || SourceVersion.isKeyword(newName)) throw new Exception("Invalid or reserved Java name");
        try (var paths=Files.walk(root)) {
            for (Path path : paths.sorted().toList()) {
                if (path.toString().endsWith(".java") && Files.isRegularFile(path) && !Files.isSymbolicLink(path)
                    && !path.toString().contains("/.git/") && !path.toString().contains("/node_modules/"))
                    sources.put(path.toRealPath(),Files.readString(path,StandardCharsets.UTF_8));
            }
        }
        if (!sources.containsKey(file)) throw new Exception("Java source is not indexed");
        String source=sources.get(file); int line=Integer.parseInt(args[2]), column=Integer.parseInt(args[3]);
        int offset=0; for(int n=1;n<line;n++) { int next=source.indexOf('\n',offset); if(next<0)throw new Exception("Invalid line"); offset=next+1; }
        offset=source.offsetByCodePoints(offset,column);
        analyze(sources,true);
        final int position=offset;
        Occurrence selected=occurrences.stream().filter(o->o.file.equals(file) && o.start<=position && position<o.end)
            .min(Comparator.comparingInt(o->o.end-o.start)).orElseThrow(()->new Exception("No resolved Java symbol at position"));
        Element symbol=selected.element; String oldName=symbol.getSimpleName().toString();
        if (Set.of("main","toString","equals","hashCode","serialVersionUID").contains(oldName)) throw new Exception("Java entrypoint or protocol name is protected");
        boolean publicContract=symbol.getModifiers().contains(Modifier.PUBLIC) || symbol.getModifiers().contains(Modifier.PROTECTED)
            || symbol.getKind()==ElementKind.FIELD || symbol.getKind()==ElementKind.PARAMETER;
        if(publicContract && !reviewed) throw new Exception("Public Java contract requires review");
        if(symbol.getKind().isClass() && symbol.getModifiers().contains(Modifier.PUBLIC)) throw new Exception("Public class renames must include their Java filename");
        if(occurrences.stream().anyMatch(o->o.element.getSimpleName().toString().equals(newName))) throw new Exception("Rename would collide with an existing Java identifier");
        if(sources.values().stream().anyMatch(s->s.contains("\""+oldName+"\""))) throw new Exception("String-based Java symbol references require review");
        Map<Path,List<Occurrence>> edits=new TreeMap<>();
        for(Occurrence o : occurrences) if(o.element.equals(symbol)) edits.computeIfAbsent(o.file,k->new ArrayList<>()).add(o);
        Map<Path,String> updated=new TreeMap<>(sources);
        for(var entry : edits.entrySet()) {
            String code=sources.get(entry.getKey()); int last=code.length()+1;
            List<Occurrence> list=entry.getValue().stream().distinct().sorted(Comparator.comparingInt(Occurrence::start).reversed()).toList();
            for(Occurrence o : list) {
                if(o.end>last) throw new Exception("Overlapping compiler edits");
                code=code.substring(0,o.start)+newName+code.substring(o.end); last=o.start;
            }
            updated.put(entry.getKey(),code);
        }
        analyze(updated,false);
        StringBuilder out=new StringBuilder("{\"edits\":["); boolean first=true;
        for(var entry : edits.entrySet()) {
            if(!first)out.append(','); first=false;
            Path p=entry.getKey(); byte[] hash=MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(p));
            StringBuilder hex=new StringBuilder(); for(byte b:hash)hex.append(String.format("%02x",b));
            out.append("{\"path\":").append(quote(root.relativize(p).toString().replace(File.separatorChar,'/')))
               .append(",\"expected_blob\":").append(quote(hex.toString())).append(",\"old_name\":").append(quote(oldName))
               .append(",\"references\":").append(entry.getValue().size()).append(",\"code\":").append(quote(updated.get(p))).append('}');
        }
        return out.append("]}").toString();
    }
    public static void main(String[] args) {
        try { System.out.print(run(args)); }
        catch(Exception error) { System.out.print("{\"error\":"+quote(error.getMessage())+"}"); System.exit(1); }
    }
}
