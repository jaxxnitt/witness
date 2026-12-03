package dev.witness.evidence;

import org.junit.runner.Description;
import org.junit.runner.JUnitCore;
import org.junit.runner.Request;
import org.junit.runner.Result;

/**
 * Runs each JUnit 4 test method in its own thread with a timeout and prints one line per
 * test: {@code RESULT<TAB>Class#method<TAB>pass|fail|timeout<TAB>message}. Launched in a
 * separate JVM by {@link DifferentialExecutor} so a hanging or crashing version cannot
 * affect the analyser.
 */
public final class TestProbe {
    private static final long TIMEOUT_MS = 5_000;

    private TestProbe() { }

    public static void main(String[] args) throws Exception {
        for (String className : args) {
            Class<?> cls;
            try {
                cls = Class.forName(className);
            } catch (Throwable t) {
                System.out.println("RESULT\t" + className + "#*\terror\tclass not loadable: " + t);
                continue;
            }
            Description d = Request.aClass(cls).getRunner().getDescription();
            for (Description child : d.getChildren()) {
                String method = child.getMethodName();
                String id = cls.getSimpleName() + "#" + method;
                Result[] holder = new Result[1];
                Thread t = new Thread(() -> holder[0] = new JUnitCore().run(Request.method(cls, method)));
                t.setDaemon(true);
                t.start();
                t.join(TIMEOUT_MS);
                if (t.isAlive() || holder[0] == null) {
                    System.out.println("RESULT\t" + id + "\ttimeout\tno result after " + TIMEOUT_MS + " ms");
                } else if (holder[0].wasSuccessful()) {
                    System.out.println("RESULT\t" + id + "\tpass\t");
                } else {
                    String msg = holder[0].getFailures().isEmpty() ? "" : String.valueOf(holder[0].getFailures().get(0).getException());
                    System.out.println("RESULT\t" + id + "\tfail\t" + msg.replace('\n', ' ').replace('\t', ' '));
                }
            }
        }
        System.out.flush();
        System.exit(0);
    }
}
