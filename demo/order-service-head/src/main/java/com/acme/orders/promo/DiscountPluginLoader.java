package com.acme.orders.promo;

import java.util.function.LongUnaryOperator;

/** Loads a discount strategy chosen at deploy time. */
public class DiscountPluginLoader {
    public LongUnaryOperator load(String className) {
        try {
            Class<?> type = Class.forName(className);
            return (LongUnaryOperator) type.getDeclaredConstructor().newInstance();
        } catch (ReflectiveOperationException e) {
            return LongUnaryOperator.identity();
        }
    }
}
