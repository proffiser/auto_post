import java.io.File;
import java.lang.reflect.Method;

/** Read the current accessibility tree; no input, account or settings actions. */
public final class NerraSnapshot {
    public static void main(String[] args) {
        Object wrapper = null;
        Class<?> wrapperType = null;
        int exit = 0;
        try {
            if (args.length != 1 || !args[0].startsWith("/data/local/tmp/nerra-native-")
                    || args[0].contains("..")) throw new IllegalArgumentException("Invalid output");
            Class<?> managerType = Class.forName("android.hardware.display.DisplayManagerGlobal");
            Object manager = managerType.getMethod("getInstance").invoke(null);
            Object display = managerType.getMethod("getRealDisplay", Integer.TYPE).invoke(manager, Integer.valueOf(0));
            Class<?> pointType = Class.forName("android.graphics.Point");
            Object point = pointType.getConstructor().newInstance();
            display.getClass().getMethod("getRealSize", pointType).invoke(display, point);
            int width = pointType.getField("x").getInt(point);
            int height = pointType.getField("y").getInt(point);
            int rotation = ((Integer)display.getClass().getMethod("getRotation").invoke(display)).intValue();
            if (width <= 0 || height <= 0 || width > 8192 || height > 8192
                    || rotation < 0 || rotation > 3) throw new IllegalArgumentException("Invalid display");
            wrapperType = Class.forName("com.android.uiautomator.core.UiAutomationShellWrapper");
            wrapper = wrapperType.getConstructor().newInstance();
            wrapperType.getMethod("connect").invoke(wrapper);
            wrapperType.getMethod("setCompressedLayoutHierarchy", Boolean.TYPE).invoke(wrapper, Boolean.TRUE);
            Object automation = wrapperType.getMethod("getUiAutomation").invoke(wrapper);
            Method getRoot = automation.getClass().getMethod("getRootInActiveWindow");
            Object root = null;
            for (int attempt = 0; attempt < 10 && root == null; attempt++) {
                Thread.sleep(150);
                root = getRoot.invoke(automation);
            }
            if (root == null) throw new IllegalStateException("No current accessibility root");
            Class<?> dumper = Class.forName("com.android.uiautomator.core.AccessibilityNodeInfoDumper");
            Method dump = null;
            for (Method method : dumper.getMethods()) {
                if (method.getName().equals("dumpWindowToFile") && method.getParameterTypes().length == 5) dump = method;
            }
            if (dump == null) throw new IllegalStateException("Unsupported system dumper");
            File output = new File(args[0]);
            dump.invoke(null, root, output, Integer.valueOf(rotation), Integer.valueOf(width), Integer.valueOf(height));
            if (!output.isFile() || output.length() <= 0) throw new IllegalStateException("Empty tree");
            System.out.println("NERRA_UI_DUMP_OK " + output.length());
        } catch (Throwable error) {
            Throwable cause = error.getCause() == null ? error : error.getCause();
            System.err.println("NERRA_UI_DUMP_ERROR " + cause.getClass().getName());
            exit = 1;
        } finally {
            if (wrapper != null && wrapperType != null) {
                try { wrapperType.getMethod("disconnect").invoke(wrapper); } catch (Throwable ignored) { }
            }
        }
        if (exit != 0) System.exit(exit);
    }
}
