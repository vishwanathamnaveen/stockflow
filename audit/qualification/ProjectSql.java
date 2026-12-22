// Isolated DolphinScheduler check. Only run against the pinned, reviewed ProjectMapper XML.
import java.io.*;
import java.util.*;
import org.apache.ibatis.builder.xml.XMLMapperBuilder;
import org.apache.ibatis.session.Configuration;

public class ProjectSql {
    public static void main(String[] args) throws Exception {
        Configuration config = new Configuration();
        // This test renders BoundSql only, so no entity instances or connection are needed.
        for (String alias : Arrays.asList("Project", "ProjectUser")) {
            config.getTypeAliasRegistry().registerAlias(
                "org.apache.dolphinscheduler.dao.entity." + alias, Map.class);
        }
        try (InputStream input = new FileInputStream(args[0])) {
            new XMLMapperBuilder(input, config, "ProjectMapper.xml", config.getSqlFragments()).parse();
        }
        System.out.println("method,admin,search,permission_value,permission_table,search_filter,parameters");
        for (String method : Arrays.asList("queryVisibleProjectListPaging", "queryVisibleProjects")) {
            for (boolean admin : new boolean[]{false,true}) {
                for (String search : new String[]{"","demo"}) {
                    Map<String,Object> inputs = new HashMap<>();
                    inputs.put("admin", admin);
                    inputs.put("userId", 42);
                    inputs.put("searchName", search);
                    String id = "org.apache.dolphinscheduler.dao.mapper.ProjectMapper." + method;
                    String sql = config.getMappedStatement(id).getBoundSql(inputs).getSql()
                        .replaceAll("\\s+", " ").toLowerCase(Locale.ROOT);
                    boolean permissions = sql.contains("from t_ds_project_user_permission ");
                    boolean filter = sql.contains("p.name like");
                    int value = admin ? 7 : 2;
                    int params = sql.length() - sql.replace("?", "").length();
                    if (!sql.contains("from t_ds_project p ") || !sql.contains(value + " as perm ")
                            || permissions == admin || filter != (!search.isEmpty() && method.endsWith("Paging"))
                            || params != ((admin ? 0 : 1) + (filter ? 2 : 0))) {
                        throw new AssertionError(method + " unexpected SQL");
                    }
                    System.out.printf("%s,%b,%b,%d,%b,%b,%d%n", method, admin, !search.isEmpty(),
                                      value, permissions, filter, params);
                }
            }
        }
    }
}
