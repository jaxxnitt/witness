package dev.witness;

import dev.witness.eval.MutationHarness;
import dev.witness.render.Renderer;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;

/** Command-line entry point. */
public final class Main {
    private Main() { }

    static final String USAGE = """
            usage:
              witness analyze --base DIR --head DIR --out DIR [--extra-src DIR]... [--tests] [--junit-cp CP] [--trace FILE]
              witness mutate  --base DIR --head DIR --out DIR [--extra-src DIR]... [--junit-cp CP] [--limit N]

            DIR is a project root containing src/main/java (and src/test/java for --tests).
            --extra-src  extra source roots compiled for symbol resolution only (e.g. framework stubs)
            --tests      differential execution: run the head test suite against base and head
            --trace      Flight Recorder JSONL trace of the agent session (context only)
            """;

    public static void main(String[] args) throws Exception {
        if (args.length == 0 || args[0].equals("-h") || args[0].equals("--help")) {
            System.out.print(USAGE);
            return;
        }
        String cmd = args[0];
        Path base = null, head = null, out = null, trace = null;
        List<Path> extra = new ArrayList<>();
        boolean tests = false;
        String junit = System.getenv().getOrDefault("WITNESS_JUNIT_CP", "");
        int limit = Integer.MAX_VALUE;
        for (int i = 1; i < args.length; i++) {
            switch (args[i]) {
                case "--base" -> base = Path.of(args[++i]);
                case "--head" -> head = Path.of(args[++i]);
                case "--out" -> out = Path.of(args[++i]);
                case "--extra-src" -> extra.add(Path.of(args[++i]));
                case "--tests" -> tests = true;
                case "--junit-cp" -> junit = args[++i];
                case "--trace" -> trace = Path.of(args[++i]);
                case "--limit" -> limit = Integer.parseInt(args[++i]);
                default -> throw new IllegalArgumentException("unknown option " + args[i] + "\n" + USAGE);
            }
        }
        if (base == null || head == null || out == null) throw new IllegalArgumentException(USAGE);
        Files.createDirectories(out);
        Path work = Files.createTempDirectory("witness-work");

        switch (cmd) {
            case "analyze" -> {
                if (tests && junit.isBlank()) throw new IllegalArgumentException("--tests needs --junit-cp or WITNESS_JUNIT_CP");
                Vbe v = Vbe.build(new Vbe.Options(base, head, extra, tests, junit, trace, work));
                Files.writeString(out.resolve("vbe.json"), Json.write(v.toJson()), StandardCharsets.UTF_8);
                Files.writeString(out.resolve("vbe.md"), Renderer.markdown(v), StandardCharsets.UTF_8);
                Files.writeString(out.resolve("vbe.html"), Renderer.html(v), StandardCharsets.UTF_8);
                System.out.println(v.verdict);
                System.out.println(v.claims.size() + " claims; vbe " + v.vbeId);
                System.out.println("wrote " + out.resolve("vbe.json") + File.pathSeparator + " vbe.md, vbe.html");
            }
            case "mutate" -> {
                if (junit.isBlank()) throw new IllegalArgumentException("mutate needs --junit-cp or WITNESS_JUNIT_CP");
                MutationHarness.run(base, head, extra, junit, out, work, limit);
            }
            default -> throw new IllegalArgumentException("unknown command " + cmd + "\n" + USAGE);
        }
    }
}
