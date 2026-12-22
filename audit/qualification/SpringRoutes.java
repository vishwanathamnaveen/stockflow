// Match concrete requests with the strategy in DolphinScheduler's application.yaml.
import java.io.*;
import java.util.*;
import org.springframework.util.AntPathMatcher;

public class SpringRoutes {
    private static final AntPathMatcher matcher = new AntPathMatcher();
    private static final Map<String, Map<String,String>> mappings = new HashMap<>();

    static String find(String verb, String path) {
        Map<String,String> routes = mappings.getOrDefault(verb, Collections.emptyMap());
        List<String> candidates = new ArrayList<>();
        for (String route : routes.keySet()) if (matcher.match(route, path)) candidates.add(route);
        if (candidates.isEmpty()) return "unmapped";
        Comparator<String> order = matcher.getPatternComparator(path);
        candidates.sort(order);
        if (candidates.size() > 1 && order.compare(candidates.get(0), candidates.get(1)) == 0)
            return "ambiguous";
        return routes.get(candidates.get(0));
    }

    public static void main(String[] args) throws IOException {
        BufferedReader reader = new BufferedReader(new InputStreamReader(System.in, "UTF-8"));
        for (String line; (line = reader.readLine()) != null;) {
            String[] row = line.split("\t");
            if ("route".equals(row[0])) {
                String previous = mappings.computeIfAbsent(row[1], k -> new LinkedHashMap<>())
                    .put(row[2], row[3]);
                if (previous != null) throw new IllegalStateException("duplicate route " + row[2]);
            } else {
                System.out.println(find(row[1],row[2]));
            }
        }
    }
}
