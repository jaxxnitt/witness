package com.acme.orders.audit;

import java.util.ArrayList;
import java.util.List;
import org.springframework.stereotype.Component;

@Component
public class AuditLogger {
    private final List<String> events = new ArrayList<>();

    public void record(String event, String id) {
        events.add(event + ":" + id);
    }

    public List<String> events() { return events; }
}
