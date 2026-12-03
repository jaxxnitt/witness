package org.springframework.stereotype;
import java.lang.annotation.*;
/** Minimal stand-in for Spring's annotation (source-compatible subset). */
@Retention(RetentionPolicy.RUNTIME) @Target(ElementType.TYPE)
public @interface Service { String value() default ""; }
